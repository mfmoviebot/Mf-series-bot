# Firebase Realtime Database structure

All persistent bot data is stored in Realtime Database. The Python Admin SDK connects using the service account configured in Render. Client rules deny all reads and writes; server-side Admin SDK credentials bypass client rules and must remain private.

## Main paths

- `/users/{telegram_user_id}`: registration, profile, language, status and activity metadata.
- `/admins/{telegram_user_id}` and `/admin_permissions/{telegram_user_id}`: admin assignment and permissions.
- `/settings/{key}` and `/bot_config/{key}`: owner-managed settings.
- `/files/{file_unique_id}`: indexed Telegram media reference and parsed metadata.
- `/file_unique_ids/{file_unique_id}`: duplicate/idempotency index.
- `/search_index/{first_character}/{file_unique_id}`: bounded candidate lookup index (maintained during indexing).
- `/movies/{id}`, `/series/{id}`, `/seasons/{id}`, `/episodes/{id}`: normalized catalog entities where populated.
- `/database_channels/{channel_id}` and `/channel_indexing/{channel_id}`: channel configuration/status.
- `/pending_reviews/{file_unique_id}`: ambiguous or incomplete metadata awaiting review.
- `/history_scans/{job_id}` and `/indexing_jobs/{job_id}`: resumable task checkpoints.
- `/premium_users/{user_id}`, `/premium_plans/{plan_id}`, `/subscriptions/{id}`: premium entitlement state.
- `/payments/{id}`: payment claims and approval audit data.
- `/referrals/{referred_user_id}` and `/referral_rewards/{id}`: referral relationship/reward state.
- `/requests/{id}`: user requests and status history.
- `/search_history/{user_id}/{id}` and `/recently_viewed/{user_id}/{id}`: per-user activity.
- `/broadcast_jobs/{job_id}`, `/send_all_jobs/{job_id}`, `/scheduled_tasks/{task_id}`: persisted work checkpoints.
- `/admin_logs/{id}`, `/error_logs/{id}`, `/backup_logs/{id}`, `/usage_stats/{key}`, `/system_status/{key}`: operational records.

## Indexes and rules

`database.rules.json` is a Realtime Database rules file with `.indexOn` declarations for common query fields. Deploy it through Firebase Console or Firebase CLI after reviewing the project ID. The root `.read` and `.write` are false. Do not add public user read/write access.

## Credentials and deployment

Set `FIREBASE_DATABASE_URL` to the database URL and `FIREBASE_SERVICE_ACCOUNT` to JSON or Base64-encoded service-account JSON in Render environment variables. Never commit the private key, exported database backups, bot token, API hash, or session strings. The Admin SDK service account has privileged access; use a dedicated, least-privilege account and rotate credentials if exposed.
