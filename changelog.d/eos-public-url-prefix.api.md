**API documentation of EOS under a path prefix.** EOS uses the `X-Forwarded-Prefix` header of a reverse
proxy, as EOSdash already does. `/docs` and `/redoc` then load `openapi.json` below the prefix, and
"Try it out" sends its requests there.
