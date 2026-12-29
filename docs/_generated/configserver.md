## Server Configuration

<!-- pyml disable line-length -->
:::{table} server
:widths: 10 20 10 5 5 30
:align: left

| Name | Environment Variable | Type | Read-Only | Default | Description |
| ---- | -------------------- | ---- | --------- | ------- | ----------- |
| eos_public_url | `EOS_SERVER__EOS_PUBLIC_URL` | `Optional[str]` | `rw` | `None` | Public EOS base URL for the link to EOS in the footer of EOSdash, including an optional proxy path prefix. Set this if browsers reach EOS by another address than EOSdash, e.g. behind a reverse proxy, or by a mapped port; it does not change the bind address or the address EOSdash uses to reach EOS. Without it, the link uses `host`, or the request host for a wildcard address, and `port`. Changes take effect after a restart of EOSdash. |
| eosdash_host | `EOS_SERVER__EOSDASH_HOST` | `str` | `rw` | `127.0.0.1` | EOSdash server IP address. Defaults to EOS server IP address. |
| eosdash_port | `EOS_SERVER__EOSDASH_PORT` | `int` | `rw` | `8504` | EOSdash server IP port number. Defaults to 8504. |
| eosdash_public_url | `EOS_SERVER__EOSDASH_PUBLIC_URL` | `Optional[str]` | `rw` | `None` | Public EOSdash base URL for redirects and error-page links, including an optional proxy path prefix. Set this for reverse proxies or mapped ports; it does not change the bind address. Without it, direct access uses the request host and EOSdash port. Raw forwarded headers are not used. |
| eosdash_supervise_interval_sec | `EOS_SERVER__EOSDASH_SUPERVISE_INTERVAL_SEC` | `int` | `rw` | `10` | Supervision interval for EOS server to supervise EOSdash [seconds]. |
| frame_ancestors | `EOS_SERVER__FRAME_ANCESTORS` | `Optional[list[str]]` | `rw` | `None` | Origins of the pages that may show EOS and EOSdash in a frame, as protection against clickjacking. Defaults to None: every page. With a list, browsers show the frame only in pages of the same origin, e.g. Home Assistant Ingress, and of the listed origins. Changes take effect in EOSdash after a restart of EOSdash. |
| host | `EOS_SERVER__HOST` | `str` | `rw` | `127.0.0.1` | EOS server IP address. Defaults to 127.0.0.1. |
| mdns_enabled | `EOS_SERVER__MDNS_ENABLED` | `bool` | `rw` | `True` | Announce the EOS server via mDNS/DNS-SD (Zeroconf) as `_akkudoktor-eos._tcp`, so clients such as Home Assistant find it. Defaults to True. A server that listens on a loopback address only (e.g. 127.0.0.1 or localhost) is not announced unless `mdns_host` is set. A failing announcement is logged, retried and does not stop EOS. Changes of this setting, `mdns_host`, `host`, `port` and `eosdash_port` take effect after a restart of EOS. |
| mdns_host | `EOS_SERVER__MDNS_HOST` | `Optional[str]` | `rw` | `None` | IP address to announce via mDNS instead of the detected ones. Defaults to None: the addresses EOS listens on, the non-loopback IPv4 interface addresses for 0.0.0.0, the IPv6 ones for :: (EOS then accepts IPv6 only). EOS checks the detected addresses every 5 minutes and announces changes. Set it if clients reach EOS on another address than the detected ones, e.g. a local reverse proxy on the same port. The announced port is always `port`. Multicast still has to reach the network: a Docker bridge network does not forward it. Changes take effect after a restart of EOS. |
| port | `EOS_SERVER__PORT` | `int` | `rw` | `8503` | EOS server IP port number. Defaults to 8503. |
| reload | `EOS_SERVER__RELOAD` | `Optional[bool]` | `rw` | `False` | Enable server auto-reload for debugging or development. Default is False. Monitors the package directory for changes and reloads the server. |
| run_as_user | `EOS_SERVER__RUN_AS_USER` | `Optional[str]` | `rw` | `None` | The name of the target user to switch to. If ``None`` (default), the current effective user is used and no privilege change is attempted. |
| startup_eosdash | `EOS_SERVER__STARTUP_EOSDASH` | `Optional[bool]` | `rw` | `True` | EOS server to start EOSdash server. Defaults to True. |
| trusted_hosts | `EOS_SERVER__TRUSTED_HOSTS` | `Optional[list[str]]` | `rw` | `None` | Host names that EOS and EOSdash may be reached by, as protection against DNS rebinding. Defaults to None: no check. With a list, requests to any other host name are refused. IP addresses, localhost, the name of the computer or container EOS runs on, and the hosts of `host`, `eosdash_host`, `eos_public_url` and `eosdash_public_url` are always allowed. List all other names in use, e.g. the one of Home Assistant for Ingress, or a Docker service name. If a wrong list locks you out, open EOSdash by its IP address. Changes take effect in EOSdash after a restart of EOSdash. |
| verbose | `EOS_SERVER__VERBOSE` | `Optional[bool]` | `rw` | `False` | Enable debug output |
:::
<!-- pyml enable line-length -->

<!-- pyml disable no-emphasis-as-heading -->
**Example Input/Output**
<!-- pyml enable no-emphasis-as-heading -->

<!-- pyml disable line-length -->
```json
   {
       "server": {
           "host": "127.0.0.1",
           "port": 8503,
           "verbose": false,
           "eos_public_url": "https://eos.example.com",
           "startup_eosdash": true,
           "eosdash_host": "127.0.0.1",
           "eosdash_port": 8504,
           "eosdash_public_url": "https://energy.example.com/dashboard",
           "trusted_hosts": null,
           "frame_ancestors": null,
           "eosdash_supervise_interval_sec": 10,
           "run_as_user": null,
           "mdns_enabled": true,
           "mdns_host": null,
           "reload": true
       }
   }
```
<!-- pyml enable line-length -->
