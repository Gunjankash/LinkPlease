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

POLL_INTERVAL = 2

BATCH_SIZE = 20

RETRY_DELAY = 5


# ============================================================
# Reconcile one delivery
# ============================================================

def reconcile_delivery(
    delivery_id: int
):

    db: Session = SessionLocal()

    try:

        delivery = (
            db.query(models.Delivery)
            .filter(
                models.Delivery.id
                == delivery_id
            )
            .first()
        )

        if not delivery:
            return

        # No DM ID means the normal worker
        # still needs to send the delivery.
        if not delivery.dm_id:
            return

        # Terminal states require no reconciliation.
        if delivery.status in (
            "delivered",
            "failed",
            "cancelled"
        ):
            return

        # ----------------------------------------------------
        # Query PseudoGram.
        #
        # GET requests do not count against the
        # DM rate limit.
        # ----------------------------------------------------

        try:

            response = httpx.get(
                f"{PSEUDOGRAM_BASE_URL}/v1/dm/"
                f"{delivery.dm_id}",
                headers={
                    "X-API-Key": API_KEY
                },
                timeout=10.0
            )

        except httpx.TimeoutException:

            print(
                f"Reconcile {delivery.id} "
                f"timed out."
            )

            return

        except httpx.RequestError as error:

            print(
                f"Reconcile {delivery.id} "
                f"request error: {error}"
            )

            return

        print(
            f"Reconcile {delivery.id} | "
            f"HTTP {response.status_code} | "
            f"{response.text}"
        )

        if response.status_code != 200:

            return

        data = response.json()

        dm_status = data.get(
            "status"
        )

        # ====================================================
        # Delivered
        # ====================================================

        if dm_status == "delivered":

            delivery.status = "delivered"

            delivery.next_attempt_at = None

        # ====================================================
        # Still queued
        # ====================================================

        elif dm_status == "queued":

            delivery.status = "queued"

            delivery.next_attempt_at = (
                datetime.utcnow()
                + timedelta(
                    seconds=POLL_INTERVAL
                )
            )

        # ====================================================
        # Failed after acceptance
        # ====================================================

        elif dm_status == "failed":

            # This is a NEW send attempt.
            #
            # The previous DM was accepted by PseudoGram
            # but later failed. Count that failed attempt
            # before deciding whether another send is allowed.

            delivery.attempts += 1

            if delivery.attempts < MAX_ATTEMPTS:

                # Remove the old dm_id so the normal worker
                # can create a new send attempt.
                #
                # The worker uses the delivery ID as the
                # Idempotency-Key, so retries remain tied
                # to the same logical delivery.

                delivery.dm_id = None

                delivery.status = "queued"

                delivery.next_attempt_at = (
                    datetime.utcnow()
                    + timedelta(
                        seconds=RETRY_DELAY
                    )
                )

                print(
                    f"Delivery {delivery.id} "
                    f"failed after acceptance. "
                    f"Attempt "
                    f"{delivery.attempts}/"
                    f"{MAX_ATTEMPTS}. "
                    f"Retry scheduled."
                )

            else:

                delivery.status = "failed"

                delivery.next_attempt_at = None

                print(
                    f"Delivery {delivery.id} "
                    f"permanently failed after "
                    f"{delivery.attempts} "
                    f"attempts."
                )

        db.commit()

    except Exception as error:

        print(
            f"Reconciliation error for "
            f"delivery {delivery_id}: "
            f"{error}"
        )

        try:
            db.rollback()
        except Exception:
            pass

    finally:

        db.close()


# ============================================================
# Reconciliation loop
# ============================================================

def process_reconciliation():

    print(
        "Reconciliation worker started."
    )

    print(
        "Poll interval: "
        f"{POLL_INTERVAL} seconds"
    )

    while True:

        db: Session = SessionLocal()

        try:

            now = datetime.utcnow()

            deliveries = (
                db.query(models.Delivery)
                .filter(
                    models.Delivery.dm_id
                    != None
                )
                .filter(
                    models.Delivery.status
                    == "queued"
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
                .limit(BATCH_SIZE)
                .all()
            )

            delivery_ids = [
                delivery.id
                for delivery in deliveries
            ]

        finally:

            db.close()

        if not delivery_ids:

            time.sleep(
                POLL_INTERVAL
            )

            continue

        for delivery_id in delivery_ids:

            reconcile_delivery(
                delivery_id
            )


# ============================================================
# Main
# ============================================================

if __name__ == "__main__":

    process_reconciliation()