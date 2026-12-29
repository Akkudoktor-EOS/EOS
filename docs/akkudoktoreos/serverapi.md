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

The URL may have a path prefix, for example `https://example.com/eos`. The proxy then has to pass
the prefix to EOS, see [](#server-api-path-prefix).

EOSdash itself still reaches EOS by `server.host` and `server.port`. With a path prefix or Home
Assistant Ingress, the footer shows the link only if `server.eos_public_url` is set. Without it, the
Home Assistant add-on shows its internal address there, see [](#server-api-addon-port). Restart EOSdash
after a change of the setting.

(server-api-path-prefix)=

### Path prefix of requests to EOS and EOSdash

If your reverse proxy strips a path prefix before forwarding requests, pass the original prefix in
`X-Forwarded-Prefix`. EOSdash uses it to build links, form actions and redirects. EOS uses it for
the API documentation (`/docs`, `/redoc`), so that it loads `openapi.json` and sends its requests
below the prefix. Traefik sets this header with its
[StripPrefix middleware](https://doc.traefik.io/traefik/reference/routing-configuration/http/middlewares/stripprefix/).
With nginx, strip the prefix and set the header in the location that forwards the requests, for
example for EOS:

```nginx
location /eos/ {
    proxy_pass http://127.0.0.1:8503/;
    proxy_set_header Host $http_host;
    proxy_set_header X-Forwarded-Prefix /eos;
}
```

EOS expects the path without the prefix, so the proxy has to strip it. EOSdash also accepts a path that
still contains the prefix.

The value must be an absolute path with one or more non-empty segments containing only ASCII
letters, digits, `.`, `_`, `~` or `-`. A trailing slash is ignored. For an invalid value, including
`/`, EOS and EOSdash generate URLs from the root. EOSdash uses a non-empty `X-Forwarded-Prefix`
before the legacy Home Assistant `X-Ingress-Path` header; EOS uses `X-Forwarded-Prefix` only.

The header applies to the requests a server receives itself. Configure `server.eosdash_public_url`
separately if EOS needs to redirect clients to the public dashboard URL, and
`server.eos_public_url` for the link from EOSdash to EOS.

(server-api-request-address)=

### Address of changes

EOS and EOSdash accept POST, PUT and DELETE requests of a browser only from their own address, and
otherwise answer with the status 403. Requests of programs, for example Home Assistant, Node-RED or
`curl`, are not affected, as they send no `Origin` header. Home Assistant Ingress needs no setup.

A reverse proxy has to pass on the host the browser requested, in `Host` or `X-Forwarded-Host`.
Traefik and Caddy do that by default. nginx needs `proxy_set_header Host $http_host;`. If your proxy
can not do that, set `server.eosdash_public_url` for EOSdash and `server.eos_public_url` for EOS to
the address in the browser, and restart EOSdash.

This is no access control: everyone who can reach EOS or EOSdash can use them.

(server-api-trusted-hosts)=

### Protection against DNS rebinding

Another website can point its own host name to the address of EOS. For your browser, EOS then belongs
to that website, and its pages can read and change everything. Many routers block that. To let EOS and
EOSdash refuse it themselves, list the host names you use in `server.trusted_hosts`, for example:

```yaml
environment:
  - EOS_SERVER__TRUSTED_HOSTS=["eos.example.com", "homeassistant.local"]
```

Both then answer all requests to another host name with the status 403. The default is no check. IP
addresses, `localhost`, the name of the computer or container EOS runs on, and the hosts of `server.host`,
`server.eosdash_host`, `server.eos_public_url` and `server.eosdash_public_url` are always allowed, so an
empty list `[]` allows only these. The internal address of the Home Assistant add-on is therefore allowed,
a Docker service name is not. The port and upper or lower case do not matter, wildcards are not supported.
Restart EOSdash after a change.

Enter names with umlauts or other special characters in the form browsers send, also in the public URLs:
`xn--mller-kva.example` for `müller.example`.

List every name that is used to reach EOS or EOSdash:

- Home Assistant Ingress: all names you open Home Assistant with, also the one for access from outside.
- Programs: for example a Docker service name (`eos` in `http://eos:8503`) or an mDNS name
  (`eos.local`) in the settings of the Home Assistant integration or Node-RED.
- A reverse proxy: the public name, if it is not already in the public URLs. If the proxy does not pass on
  `Host`, EOS can not see the name. The proxy then has to refuse unknown names itself.
  `X-Forwarded-Host` does not count, because a website could set it.

If a wrong list locks you out, open EOSdash, or Home Assistant for Ingress, by its IP address and correct
the list. You can also set `EOS_SERVER__TRUSTED_HOSTS`, which takes precedence over the configuration file.

Check the list after a change:

- If an entry in the configuration file is not a host name, for example `http://eos.lan`, there is no check
  after the next start, and only the log says so. EOS then runs with the default configuration and does
  not plan until the file is corrected. In a file of an older version, it leaves out only this setting.
- In `EOS_SERVER__TRUSTED_HOSTS`, the value has to be a list with brackets and quotes. With `eos.lan` instead
  of `["eos.lan"]`, EOS does not start.
- If you restore the configuration from a file that does not hold `server.trusted_hosts`, there is no check
  any more, unless `EOS_SERVER__TRUSTED_HOSTS` is set. The same applies to `server.frame_ancestors`.

(server-api-addon-port)=

#### Address and port of the Home Assistant add-on

The add-on does not publish the port 8503 of EOS in your network. Other computers can then not reach EOS
at all, and you do not need `server.trusted_hosts`. EOSdash works through Ingress.

Integrations in Home Assistant and other add-ons use the internal address. For the add-on from the
repository `https://github.com/Akkudoktor-EOS/EOS` it is `http://ec9bffb2-eos:8503`. A repository with
another address, such as a fork, gives another prefix. The page of the add-on shows the host name. The
internal address does not open in a browser.

Publish the port only if a program outside of Home Assistant uses the REST API, for example Node-RED on
another computer. Everyone in your network can then use EOS, as it has no login:

1. Open the network settings of the add-on and turn on `Show disabled ports`. Enter `8503` as the host
   port of `8503/tcp`, save, and restart the add-on.
2. List the host names you use in `server.trusted_hosts`, see above.

Up to EOS 0.4.2 the add-on published the port by default. If you ever saved the network settings, for
example to open `8504`, the port `8503` can stay open after the update: clear the host port of `8503/tcp`
to close it.

(server-api-frame-ancestors)=

### Protection against framing

A page of another website can show EOSdash in a frame and get you to click in it. With
`server.frame_ancestors`, browsers show EOS and EOSdash in a frame only in pages of the same origin and of
the origins you list. An empty list `[]` allows only the same origin. The default is no restriction.

Home Assistant Ingress works with an empty list. A dashboard of Home Assistant that shows a standalone
EOSdash, for example in a webpage card, has another origin, as the port counts. List it with scheme and
port: `["http://homeassistant.local:8123"]`. Wildcards and IPv6 addresses are not supported. Restart EOSdash
after a change.
