% SPDX-License-Identifier: Apache-2.0
(server-api-page)=

# Server API

```{include} /_generated/openapi.md
:start-line: 2
:relative-docs: ..
:relative-images:
```

## Dashboard redirects behind a reverse proxy

For direct access, EOS redirects to the request host with the configured
`server.eosdash_port`. IPv4, hostnames and bracketed IPv6 addresses are supported.

If a reverse proxy exposes EOSdash through HTTPS, another public port or a path
prefix, set `server.eosdash_public_url` to the externally reachable dashboard base
URL, for example `https://energy.example.com` or
`https://energy.example.com:9443/dashboard`. EOS preserves this scheme, port and
prefix for redirects and the dashboard link on error pages. Configure the proxy
to route that base URL to EOSdash; this setting does not configure the proxy or
change the dashboard's bind address.

The base URL must not include credentials, a query or a fragment. A request for
`/eosdash/health` with the second example redirects to
`https://energy.example.com:9443/dashboard/eosdash/health`. Raw
`X-Forwarded-Host` and `X-Forwarded-Proto` headers do not override the configured
URL. Without an explicit public URL, scheme handling follows the ASGI server's
trusted-proxy configuration; EOS cannot infer an external dashboard route from
forwarding headers.

### Link from EOSdash to EOS

The footer of EOSdash shows the address of EOS and links to its API documentation. By default it
uses `server.host`, or the host name of the dashboard if `server.host` is a wildcard address such
as `0.0.0.0`, together with `server.port` and `http`. If browsers reach EOS by another host name,
scheme or port, set `server.eos_public_url` to that address, for example with Docker Compose:

```yaml
environment:
  - EOS_SERVER__EOS_PUBLIC_URL=https://eos.example.com
  - EOS_SERVER__EOSDASH_PUBLIC_URL=https://dash.example.com
```

A path prefix is allowed, too. The API documentation then loads `/openapi.json` without the prefix,
so the proxy has to route that path to EOS as well.

EOSdash itself still reaches EOS by `server.host` and `server.port`. With a path prefix or Home
Assistant Ingress, the footer shows the link only if `server.eos_public_url` is set. Restart EOSdash
after a change of the setting.

### Path prefix of requests to EOSdash

If your reverse proxy strips a path prefix before forwarding requests to EOSdash,
pass the original prefix in `X-Forwarded-Prefix`. EOSdash uses it to build links,
form actions and redirects. Traefik sets this header with its
[StripPrefix middleware](https://doc.traefik.io/traefik/reference/routing-configuration/http/middlewares/stripprefix/).
With nginx, set the header in the location that forwards requests to EOSdash:

```nginx
proxy_set_header X-Forwarded-Prefix /dashboard;
```

EOSdash uses a non-empty `X-Forwarded-Prefix` before the legacy Home Assistant
`X-Ingress-Path` header. The value must be an absolute path with one or more
non-empty segments containing only ASCII letters, digits, `.`, `_`, `~` or `-`.
A trailing slash is ignored. For an invalid value, including `/`, EOSdash
generates URLs from the root.

Configure `server.eosdash_public_url` separately if EOS needs to redirect
clients to the public dashboard URL. The prefix header applies to requests
received by EOSdash itself.
