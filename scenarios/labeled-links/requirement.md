# Optional public labels on new links

- Keep the stage 1 API and migration support. A caller who can create links may supply a public label on POST /api/links. No edit or delete endpoint.
- If supplied, label must be a JSON string with 1 to 40 Unicode code points after Java String.strip(). Reject ISO control characters anywhere in the original value. Duplicate labels are allowed.
- Invalid input returns HTTP 400 with a problem body and saves nothing. Null, empty, blank and non-string labels are invalid.
- A supplied label appears stripped in the creation response and GET /api/links/{code}. Omit the label field entirely for old links and new links without a label.
- Do not expose labels during redirects or change the destination. Preserve labels after restart. Include focused tests, API usage and migration notes.
