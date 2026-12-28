# job-runner

Scheduled GitHub Actions jobs: a job-post scanner/mailer (`assistant/`) and a LinkedIn post pipeline (`linkedin/`).

- Personal files are not in plain text: they ship only inside `private.tar.gz.enc` (AES-256, key in Actions secrets).
- Run state lives on branches `outreach-state` and `linkedin-state`, encrypted the same way.
- Program output is written to encrypted logs; the public Actions log shows only exit codes.
