import os
import time
from datetime import datetime, timedelta

import httpx
from dotenv import load_dotenv
from sqlalchemy.orm import Session

import models
from database import SessionLocal


# ============================================================
# Configuration
# ============================================================

load_dotenv()

API_KEY = os.getenv(
    "PSEUDOGRAM_API_KEY",
    ""
)

PSEUDOGRAM_BASE_URL = (
    "https://pseudogram-api.onrender.com"
)

MAX_ATTEMPTS = 3

# PseudoGram allows 10 DM requests
# per rolling 60 seconds.
RATE_LIMIT_COUNT = 10
RATE_LIMIT_WINDOW = 60

DEFAULT_RETRY_DELAY = 5
MAX_RETRY_DELAY = 60


# ============================================================
# Rate limiter
# ============================================================

request_times = []


def wait_for_rate_limit():

    global request_times

    while True:

        now = time.time()

        request_times = [
            timestamp
            for timestamp in request_times
            if now - timestamp < RATE_LIMIT_WINDOW
        ]

        if len(request_times) < RATE_LIMIT_COUNT:

            request_times.append(now)

            return

        oldest = min(request_times)

        wait_seconds = (
            RATE_LIMIT_WINDOW
            - (now - oldest)
            + 0.1
        )

        wait_seconds = max(
            wait_seconds,
            0.1
        )

        print(
            f"Rate limit reached. "
            f"Waiting {wait_seconds:.1f}s..."
        )

        time.sleep(wait_seconds)


# ============================================================
# Retry calculation
# ============================================================

def calculate_backoff(attempts: int):

    delay = DEFAULT_RETRY_DELAY * (
        2 ** max(attempts - 1, 0)
    )

    return min(
        delay,
        MAX_RETRY_DELAY
    )


# ============================================================
# Schedule retry
# ============================================================

def schedule_retry(
    delivery,
    retry_seconds=None
):

    if delivery.attempts >= MAX_ATTEMPTS:

        delivery.status = "failed"
        delivery.next_attempt_at = None

        return

    if retry_seconds is None:

        retry_seconds = calculate_backoff(
            delivery.attempts
        )

    delivery.status = "queued"

    delivery.next_attempt_at = (
        datetime.utcnow()
        + timedelta(
            seconds=retry_seconds
        )
    )


# ============================================================
# Send one delivery
# ============================================================

def send_delivery(
    delivery_id: int
):

    db: Session = SessionLocal()

    try:

        delivery = (
            db.query(models.Delivery)
            .filter(
                models.Delivery.id == delivery_id
            )
            .first()
        )

        if not delivery:
            return

        if delivery.status != "queued":
            return

        # Accepted DMs are handled by reconciler.
        if delivery.dm_id:
            return

        if delivery.next_attempt_at:

            if (
                delivery.next_attempt_at
                > datetime.utcnow()
            ):
                return

        if delivery.attempts >= MAX_ATTEMPTS:

            delivery.status = "failed"
            delivery.next_attempt_at = None

            db.commit()

            print(
                f"Delivery {delivery.id} "
                f"permanently failed after "
                f"{delivery.attempts} attempts"
            )

            return

        rule = (
            db.query(models.Rule)
            .filter(
                models.Rule.id
                == delivery.rule_id
            )
            .first()
        )

        if not rule:

            delivery.status = "failed"
            delivery.next_attempt_at = None

            db.commit()

            return

        # ----------------------------------------------------
        # Respect our outgoing rate limit.
        # ----------------------------------------------------

        wait_for_rate_limit()

        payload = {
            "recipient_user_id":
                delivery.user_id,

            "message":
                rule.dm_message,

            "comment_id":
                delivery.comment_id
        }

        headers = {
            "X-API-Key": API_KEY,

            # Makes retries safe if the first request
            # reached PseudoGram but our connection failed.
            "Idempotency-Key":
                f"delivery-{delivery.id}"
        }

        try:

            response = httpx.post(
                f"{PSEUDOGRAM_BASE_URL}/v1/dm/send",
                json=payload,
                headers=headers,
                timeout=10.0
            )

        except httpx.TimeoutException:

            # A timeout means we don't know whether
            # PseudoGram accepted the request.
            #
            # Do NOT create a second logical delivery.
            # Idempotency-Key protects the retry.

            delivery.attempts += 1

            schedule_retry(
                delivery
            )

            db.commit()

            print(
                f"Delivery {delivery.id} "
                f"timed out on attempt "
                f"{delivery.attempts}"
            )

            return

        except httpx.RequestError as error:

            delivery.attempts += 1

            schedule_retry(
                delivery
            )

            db.commit()

            print(
                f"Delivery {delivery.id} "
                f"request error: {error}"
            )

            return

        print(
            f"Delivery {delivery.id} | "
            f"HTTP {response.status_code} | "
            f"{response.text}"
        )

        # ====================================================
        # SUCCESS / ACCEPTED
        # ====================================================

        if response.status_code in (
            200,
            202
        ):

            # This was a real DM attempt.
            delivery.attempts += 1

            data = response.json()

            dm_id = data.get(
                "dm_id"
            )

            api_status = data.get(
                "status"
            )

            if dm_id:

                delivery.dm_id = dm_id

            if api_status == "delivered":

                delivery.status = "delivered"

                delivery.next_attempt_at = None

            elif api_status == "queued":

                # 202 means accepted, NOT delivered.
                # Reconciler will check the real status.

                delivery.status = "queued"

                delivery.next_attempt_at = None

            else:

                schedule_retry(
                    delivery
                )

        # ====================================================
        # RATE LIMITED
        # ====================================================

        elif response.status_code == 429:

            # IMPORTANT:
            # 429 is not a delivery attempt.
            #
            # We were prevented from making the request.
            # Respect Retry-After and try again.

            retry_after = response.headers.get(
                "Retry-After"
            )

            try:

                retry_seconds = int(
                    retry_after
                )

            except (
                TypeError,
                ValueError
            ):

                retry_seconds = (
                    RATE_LIMIT_WINDOW
                )

            retry_seconds = max(
                retry_seconds,
                1
            )

            delivery.status = "queued"

            delivery.next_attempt_at = (
                datetime.utcnow()
                + timedelta(
                    seconds=retry_seconds
                )
            )

            db.commit()

            print(
                f"Delivery {delivery.id} "
                f"rate limited. "
                f"Retrying in "
                f"{retry_seconds}s."
            )

            return

        # ====================================================
        # TEMPORARY SERVER ERROR
        # ====================================================

        elif response.status_code >= 500:

            delivery.attempts += 1

            schedule_retry(
                delivery
            )

        # ====================================================
        # INVALID REQUEST
        # ====================================================

        elif response.status_code == 400:

            # Invalid payload is not recoverable.

            delivery.attempts += 1

            delivery.status = "failed"
            delivery.next_attempt_at = None

        # ====================================================
        # OTHER RESPONSES
        # ====================================================

        else:

            delivery.attempts += 1

            schedule_retry(
                delivery
            )

        db.commit()

    except Exception as error:

        print(
            f"Worker error for delivery "
            f"{delivery_id}: {error}"
        )

        try:
            db.rollback()
        except Exception:
            pass

    finally:

        db.close()


# ============================================================
# Queue processor
# ============================================================

def process_queue():

    print(
        "Background worker started."
    )

    print(
        "Rate limit: "
        f"{RATE_LIMIT_COUNT} requests / "
        f"{RATE_LIMIT_WINDOW} seconds"
    )

    print(
        "Concurrency: 1"
    )

    while True:

        db: Session = SessionLocal()

        try:

            now = datetime.utcnow()

            delivery = (
                db.query(models.Delivery)
                .filter(
                    models.Delivery.status
                    == "queued"
                )
                .filter(
                    models.Delivery.dm_id
                    == None
                )
                .filter(
                    models.Delivery.attempts
                    < MAX_ATTEMPTS
                )
                .filter(
                    (
                        models.Delivery.next_attempt_at
                        == None
                    )
                    |
                    (
                        models.Delivery.next_attempt_at
                        <= now
                    )
                )
                .order_by(
                    models.Delivery.id
                )
                .first()
            )

            delivery_id = (
                delivery.id
                if delivery
                else None
            )

        finally:

            db.close()

        if delivery_id is None:

            time.sleep(1)

            continue

        send_delivery(
            delivery_id
        )


# ============================================================
# Main
# ============================================================

if __name__ == "__main__":

    process_queue()