- image pull failure handled with 3 retries and then notify

- notification for every alert is also sent to a webhook (set WEBHOOK_URL in .env)

- more robust database, which stores container events along with monitoring metrics in SQLite database.and default retention day =0 which makes it persistant.