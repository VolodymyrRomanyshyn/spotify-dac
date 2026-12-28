# Sign-in

Shown only when the web interface uses a password. When the server answers a request with 401, the sign-in screen covers
the app. After it, the app opens on the same screen.

- One field, with "Show password". The device name is shown when this browser has seen it before.
- A wrong password shows "Wrong password" and clears the field.
- A session lasts 12 hours, and ends when the web service restarts, for example after an update.
- A new password ends every sign-in. Only the page of the setup that has set it signs in again by itself.
- **Sign out** is at the end of the Settings list.

`POST /api/login` with `{password}` sets the session cookie; `POST /api/logout` ends the session. The password is never put
in an address.
