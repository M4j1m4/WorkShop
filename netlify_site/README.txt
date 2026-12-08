Work Shop AMT Netlify proxy site

This site forwards every request to the Flask application hosted on Render.
It deliberately does not ship a separate static UI: Render serves the same
Flask pages used by the complete local project, so design and functionality
stay together and all accounts share the PostgreSQL-backed data.

The Render service hostname is configured in _redirects as:
https://work-shop-amt-backend.onrender.com
If Render assigns a different hostname, replace that hostname in _redirects
before uploading this folder to Netlify Drop.
