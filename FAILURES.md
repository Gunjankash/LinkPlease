What are the failures?

* If the server restarts while a retry is waiting, that retry can be lost because the retry schedule is kept in memory. Means basically if server dies then the waiting retry disappears.
* Suppose there are two matching comments from the same user arriving at almost exactly the same time, both can check the database before either one records the delivery. This could cause both requests to try sending a DM. So in this race condition the same user will have 2 dms.
* The mock API can return `202 Accepted` for a DM even though that DM can fail later. If our application stops before checking the final status from the mock API, our local database can temporarily show the delivery as queued even though the mock API has eventually marked it as failed.
* Again if the mock API keeps returning `500` errors or `429` rate-limit responses until the maximum retry limit is reached, the delivery is eventually marked as failed. At that point the system stops retrying, so that particular DM will not be delivered unless it is manually handled again.



