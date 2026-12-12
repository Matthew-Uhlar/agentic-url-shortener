# Password protection for short links

This is the test profile for an explicitly clarified, opt-in change. Never use real credentials.

- Preserve the stage 1 API and existing links. Password protection is optional when creating new links.
- POST /api/links accepts an optional password of 12 to 128 characters. Refuse blank, null or invalid passwords. Use a separate random salt per link and a slow password hash. Never return a password or hash.
- Hide the destination of protected links on GET, HEAD and metadata access. Return 401 without a Location header and prevent caching.
- POST /{code}/unlock with a JSON password returns 303 and the destination only on success. Wrong passwords get 401. No reusable token or automatic unlock on subsequent requests.
- Limit unlock attempts per protected link to five in a minute. Return 429 beyond that limit. Protection and limits survive restart.
- Add regression tests and document the API, trade-offs and failure modes.
