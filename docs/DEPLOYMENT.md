# Deployment & Operational Safety

## Active Development Environment: Windows Local

- All active engineering, auditing, and testing run locally on Windows against local SQLite (`data/intern_tracker.db`).
- Keep `lifecycle.dry_run = true` and `lifecycle.allow_auto_closure = false` in [data/automation_config.json](../data/automation_config.json) unless explicitly authorized.
- Back up `data/intern_tracker.db` to `data/backups/` (gitignored) before any persistent schema or data change.

## Paused Reference Deployment: AWS EC2 (Do Not Touch)

An earlier soak-test deployment exists on AWS EC2 as a **paused reference environment**:
- **Region / Instance:** Sydney (`ap-southeast-2`), `t3.micro`, Amazon Linux 2023 (1 GiB RAM, 20 GB gp3)
- **Path & Process:** `/home/ec2-user/Intern_Tracker`, PID `29775` (`/home/ec2-user/intern-tracker-scheduler.pid`), log `/home/ec2-user/intern-tracker-scheduler.log`
- **State at handover:** `is_paused = true`, `active_batch_run_id = null`, `allow_auto_closure = false`, `lifecycle.dry_run = true`, historical inventory `7,048` jobs (including `1,223` historical `AGING`/`STALE` records created before the EC2 dry-run bugfix).

### Mandatory AWS & Production Guardrails
1. **Do not** SSH into, deploy to, resume, stop, terminate, or modify AWS EC2 resources during local development.
2. **Do not** point local `.env` or `DATABASE_URL` at the EC2/production database.
3. **Do not** run `lifecycle-apply` or enable `allow_auto_closure` without explicit user approval.
4. Any cleanup of historical `AGING`/`STALE` records on EC2 (when later authorized) must be performed via a separate, backed-up, audited migration.
