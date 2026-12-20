# HVR uptime

GitHub Actions checks the existing heartbeat and public YouTube page, with two bad readings required before a Telegram alert. A public live result suppresses an outage; recovery requires public live evidence or a fresh heartbeat reporting live. Unknown readings preserve state. Telegram delivery must return an accepted message ID; failures leave alerts retryable and fail the run. `./check.sh --dry-run` never sends or records a delivery and is not a substitute for a real notification.

The schedule uses off-peak five-minute slots as a mitigation, not a cadence guarantee. GitHub scheduled workflows are best-effort and can be delayed or skipped for hours. A completed real evaluation updates a small UTC-dated receipt with its outcome, including unknown readings and delivery failures; the receipt changes only when the date or outcome changes. This helps demonstrate repository activity; this does not prove the scheduler is healthy or that any inactivity warning has cleared. Use an independent offsite scheduler and dead-man monitor for dependable monitoring and missed-check alerts.

A manually dispatched `notification_test` sends a synthetic outage and recovery through the same Telegram delivery function, clearly labeled as tests. It uses temporary state and does not read or change production state or the daily receipt. Scheduled runs never invoke it. A failed first delivery stops the test; inspect the run before retrying to avoid duplicate messages.

The public check looks for global markers in the channel/live HTML; it does not verify playback or the identity of the currently playing video.

Run offline tests with `python3 -m unittest discover -s tests -v`. No extra packages are needed.
