# Work Shop AMT — Full-stack deployment

This deployment keeps the complete Flask website as the single source for the UI and application logic. Render runs Flask + Gunicorn and PostgreSQL stores shared users, posts, comments, jobs, applications, forum questions/replies, and messages. Netlify acts as a reverse proxy to the Render service, so it does not substitute a separate static/mobile interface.

## Deploy backend and database to Render

1. Push this project folder to a GitHub repository.
2. In Render, choose **New → Blueprint** and connect the repository containing `render.yaml`.
3. Review the blueprint. It creates a PostgreSQL database and the `work-shop-amt-backend` web service. The web service has a persistent disk for private license-image uploads.
4. When Render asks for unsupplied environment values, set:
   - `BOOTSTRAP_ADMIN_EMAIL`: the email you want to use for the first administrator account.
   - `BOOTSTRAP_ADMIN_PASSWORD`: a unique password of at least 12 characters.
5. Deploy. Wait for the service to become live at `https://work-shop-amt-backend.onrender.com` (or use the hostname Render actually assigns).

Production PostgreSQL starts with a clean database and creates only the administrator account you configure. It does not seed the sample/demo accounts used by local SQLite development. Register other users through the website.

## Configure password-reset email delivery

The sign-in page includes a **Forgot password?** link. The app emails a six-digit verification code, expires it after 10 minutes, limits code attempts, and allows a password change only after the code is validated. Email delivery requires an SMTP account; the feature will not send email until these environment variables are configured in **Render → your web service → Environment**:

- `SMTP_HOST`: your email provider SMTP host (for Gmail, `smtp.gmail.com`).
- `SMTP_PORT`: `587` for STARTTLS (or `465` for SSL).
- `SMTP_USERNAME`: the SMTP login/account email.
- `SMTP_PASSWORD`: the SMTP password or provider-issued app password. For Gmail, use a Google App Password, not your normal account password.
- `SMTP_FROM_EMAIL`: the sender address (usually the same as `SMTP_USERNAME`).
- `SMTP_USE_TLS`: `1` when using port `587`.
- `SMTP_USE_SSL`: `0` when using port `587`; set to `1` when using port `465`.

Keep SMTP credentials private and enter them only in Render's environment settings, never in source code or GitHub. After saving the variables, redeploy/restart the Render service. Test using an account email that you can access, and check the spam folder if the message does not appear.

## Deploy the Netlify proxy

1. Confirm the Render backend is live first.
2. Open `netlify_site/_redirects`. It currently points to `https://work-shop-amt-backend.onrender.com`.
3. If Render assigned a different hostname, replace that hostname in `_redirects` and save.
4. Open Netlify Drop and drag the **netlify_site** folder into the upload area.
5. Open the Netlify URL. Requests are proxied to Render, and Flask serves the complete desktop website and all application routes.

No CORS configuration is required because the browser accesses the app through the Netlify URL and Netlify proxies requests server-side.

## Local development

From `backend/work_shop` in PowerShell:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python app.py
```

Without `DATABASE_URL`, local development continues to use SQLite (`workshop.db`) and its existing sample data.

## Important deployment notes

- The Render service and PostgreSQL database are separate from the local `workshop.db`. Existing local SQLite users/posts/messages are not automatically copied into PostgreSQL. The production database starts clean with the bootstrap administrator; use a planned data migration if you need to retain local records.
- Keep `SECRET_KEY`, administrator credentials, and `DATABASE_URL` private. Do not commit secrets to GitHub.
- License images are stored on the Render persistent disk at `/var/data/licenses`; they are not exposed as public static files.
- The CAAP reviewer PDF is served from the Flask app's `static` folder.
- This package includes deployment configuration, but it has not been deployed to Render or Netlify from this environment. Verify the live site, registration, login, posts, forum replies, applications, messaging, and admin workflows after deployment.

## Community interaction features

The application also includes:

- Admin account deletion from **CMS → Member directory**. The current admin cannot delete their own account, and the only remaining administrator cannot be deleted. Deleting a user removes their dependent community content and messages; jobs created by that user remain, with the creator reference cleared.
- In-app notifications for new direct messages and post likes. The Notifications link in the header displays the unread count. Notifications appear when the recipient next loads or refreshes the app; this is not browser push notification delivery.
- Functional post likes with like counts and toggle behavior.
- **Share to profile** records a post on the sharer's profile. Shared posts appear on both the public profile (`/people/<user-id>`) and the signed-in user's **My profile** page. A user can share a given post once.

The new `post_likes`, `post_shares`, and `notifications` tables are created automatically at startup for both SQLite and PostgreSQL deployments. Existing users and application records are retained; no database reset is needed.


## Navigation badges and connection management

- The Feed, People, Jobs, Forum, and Messages tabs display numeric counts for new items or unread messages. Feed, People, Jobs, and Forum counts are based on the last time the signed-in user opened that section; opening the section marks its current items as seen. Messages counts unread incoming messages and clears as the user opens the relevant conversation.
- The Notifications tab shows the number of pending connection requests. Its page lists requests with **Accept** and **Decline** actions. Accepting a request creates an accepted connection and notifies the requester.
- Public profiles display the member's accepted connection count and, when viewed by another signed-in member, mutual connection names and count. The signed-in profile settings page also displays the member's connection count.
- Counts refresh when a page is loaded or navigated to; these are in-app badges, not live push notifications.
- The `user_section_reads` table is created automatically at startup. Existing PostgreSQL and SQLite data are retained; no database reset is needed.
