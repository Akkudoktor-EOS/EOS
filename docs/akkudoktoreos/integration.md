% SPDX-License-Identifier: Apache-2.0
(integration-page)=

# Integration

EOS operates as a [REST](https://en.wikipedia.org/wiki/REST) [API](https://restfulapi.net/) server,
allowing for seamless integration with a wide range of home automation systems.

(network-discovery)=

## Network Discovery (mDNS)

EOS announces itself on the local network via mDNS/DNS-SD (Zeroconf), the protocol that Home
Assistant, `avahi-browse` and `dns-sd` use to find devices. Clients find EOS without a
configured address.

The service has the type `_akkudoktor-eos._tcp`, the instance name
`EOS (<host name>) <first 4 characters of the instance id>` and the port of the EOS server
(`server.port`, default 8503). The id characters tell installations on hosts with the same name
apart, e.g. two containers. Its TXT record holds:

| Key | Value |
|---|---|
| `version` | The EOS version. |
| `path` | The base path of the REST API, `/v1`. |
| `eosdash_port` | The port of EOSdash (`server.eosdash_port`), only if EOS starts EOSdash (`server.startup_eosdash`). |
| `id` | A random instance id. It stays the same across restarts and address changes. |

EOS creates the instance id on the first start and keeps it in the file `instance_id` in
`general.data_folder_path`. It is a random UUID without any personal data. Delete the file to
get a new id.

To check the announcement from another computer on the network:

```bash
# Linux
avahi-browse --resolve _akkudoktor-eos._tcp
# macOS
dns-sd -B _akkudoktor-eos._tcp
```

### Which address is announced

- `server.host` is `0.0.0.0`: EOS announces the IPv4 addresses of all network interfaces,
  the one of the default route first. It leaves out loopback and link-local addresses and
  those of container, VM, VPN and overlay interfaces (`docker*`, `br-*`, `veth*`, `virbr*`,
  `bridge*`, `vEthernet*`, `utun*`, `tailscale*`, `wg*`, `podman*`, `cni*`, `flannel*`,
  `zt*`).
- `server.host` is `::`: the same for the IPv6 addresses. EOS then accepts IPv6 connections
  only, so it announces no IPv4 address. IPv6 temporary (privacy) addresses can not be told
  apart and may be announced too.
- `server.host` is a specific address: EOS announces that address.
- `server.host` is a loopback address (`127.0.0.1`, `::1`, `localhost`, the default): EOS
  is not announced, because no other host can connect to it.
- `server.mdns_host` is set: EOS announces this IP address instead, also when it listens on
  a loopback address, e.g. behind a local reverse proxy on the same port. The announced port
  is always `server.port`.

EOS checks the detected addresses every 5 minutes and announces changes, e.g. after a new DHCP
lease. If there is no address yet when EOS starts, or the announcement fails, it tries again
every 30 seconds. Changes of the `server` settings take effect after a restart of EOS.

EOS answers mDNS queries (UDP port 5353, also unicast queries) only on the interfaces of the
announced addresses; with a `server.mdns_host` that is no address of the host, on all of them.
Everyone on the local network can see the EOS version and ports.

### Disable the announcement

Set `server.mdns_enabled` to `false`, for example with the environment variable
`EOS_SERVER__MDNS_ENABLED=false`. If the announcement fails, for example because no multicast
socket can be opened, EOS logs a warning, runs without it and tries again later.

### Where discovery works

mDNS uses multicast, which does not cross routers and network bridges. Discovery works for:

- EOS installed from source, a release package or as a systemd service on a host in the same
  network as the client.
- EOS in Docker with the host network on Linux, see
  [Docker with the host network](#network-discovery-docker-host).

Discovery does not work for EOS in a Docker bridge network: the bridge does not forward
multicast to the local network. The shipped Docker setup (`docker-compose.yaml`, the
`docker run` examples) uses a bridge network with port mapping. `server.mdns_host` does not
change that, it only sets the announced address. Docker Desktop on macOS and Windows runs
containers in a virtual machine, so multicast does not reach the local network there either,
even with host networking. In these cases enter the address of EOS in the client by hand.

(network-discovery-docker-host)=

### Docker with the host network

On Linux, the override file `docker-compose.host.yaml` runs EOS in the network of the host,
so the announcement reaches the local network:

```bash
docker compose -f docker-compose.yaml -f docker-compose.host.yaml up -d
```

For `docker run`, replace `-p 8503:8503 -p 8504:8504` with `--network host`.

With the host network:

- EOS listens directly on the host ports `EOS_SERVER__PORT` and `EOS_SERVER__EOSDASH_PORT`
  (`.env`, default 8503 and 8504). There is no port mapping, and the ports must be free on the
  host.
- EOS is reachable on all addresses of the host and shares the network of the host.
- Other containers can no longer reach EOS by the service name `eos` in the compose network.
  They reach it on an address of the host instead.
- It works on Linux only. Docker Desktop on macOS and Windows has no host network that reaches
  the local network, use the shipped bridge setup there.

## EOSdash

`EOSdash` is a lightweight support dashboard for EOS. It is pre-integrated with EOS. When enabled,
it can be accessed by navigating to [http://localhost:8503](http://localhost:8503) in your browser.

## Node-RED

[Node-RED](https://nodered.org/) is a programming tool designed for connecting hardware devices,
APIs, and online services in creative and practical ways.

Andreas Schmitz uses [Node-RED](https://nodered.org/) as part of his home automation setup.

### Node-Red Resources

- [Installation Guide (German)](https://www.youtube.com/playlist?list=PL8_vk9A-s7zLD865Oou6y3EeQLlNtu-Hn)
  \— A detailed guide on integrating EOS with `Node-RED`.

### Validate prices before requesting a plan

A flow that starts a price check and optimization in parallel can read the previous check's
result. After an EOS restart this can block a valid new plan, even when the price request
finishes successfully a moment later. Wire the optimization trigger **after** price validation.

The [importable preflight example](../_static/nodered-price-preflight.json) uses only core
Node-RED nodes and EOS's raw price series API. Import the JSON through the editor's
[Import dialog](https://nodered.org/docs/user-guide/editor/workspace/import-export).

1. Move the example nodes into your existing optimizer tab so they share its flow context.
   Use cut and paste: copied nodes get new IDs, and the Catch node **Price/update errors**
   only handles the preflight nodes it lists by ID, so the tab's own error handlers stay
   in charge of all other nodes. Set the flow environment variable `EOS_BASE_URL` to your
   EOS server URL. Run Node-RED in the same timezone as EOS. This example requires
   15-minute raw price records.
2. Send messages with `topic: "rc_optimize"` from your optimization timer to
   **Price check requests**, removing any direct timer connection to the optimizer.
3. Connect **Validated: build fresh optimize request** to the function that reads current
   SoCs, forecasts and configuration and builds your `POST /v1/optimize` request. The output
   contains only the trigger topic; it does not forward the price HTTP response as a request body.
4. Connect **Reload all forecast inputs** to your existing forecast readers. Once all inputs
   have been refreshed successfully, send the message to **Forecast inputs reloaded**,
   preserving its `msg.rcRecoveryStarted` value. If your request builder already fetches and
   validates every forecast on demand, connect these two links directly. The next regular
   timer requests the plan after completion.

The example reads `/v1/prediction/series` with `processing=raw`. The default resampled
`/v1/prediction/list` response can interpolate missing numeric values, which would hide gaps.
The check matches exact timestamps for every remaining slot until the next local midnight,
including days with 92 or 100 quarter-hours. Zero and negative prices are valid. Missing past
slots do not block the remaining day. Truncated responses, missing future slots, HTTP failures
and responses crossing midnight do block a new optimization trigger. Background checks with
other topics update coverage without starting optimization.

An empty raw series after a server restart can request `POST /v1/prediction/update`, provided
`flow.rcBusy` is false. Set that flag during your optimization request if your integration
uses it. Partial price gaps do not start this recovery path. If the update or reload
completion is missing, a subsequent check with empty or complete prices retries the update
after five minutes. Plan requests wait for completion. If you imported an earlier version of
this example, add the **Forecast inputs reloaded** connection when replacing it.
The price read times out after 30 seconds, the update after 240 seconds (`msg.requestTimeout`).
`flow.rcPriceCoverage` records the check; `flow.rcPredictionRecovery` records recovery progress.
Handle HTTP/validation failures in your existing plan-age fallback rather than executing an
old plan as a fresh result.

This check validates the stored raw series for the remaining current day. Raw prices exclude
fees, but providers can also store extrapolated prices beyond the published horizon. Verify
publication coverage against your provider when that distinction matters. The check does not
validate tomorrow's prices, other forecasts, SoC freshness or device commands; keep those checks
in your existing integration. See [the upgrade guide](upgrade-ohmrakel42.md) for API contracts.

The example does not run on deployment and its forecast links are initially unconnected.
Run its Function-node regression tests with `node --test tests/nodered_price_preflight.cjs`.

## Home Assistant

[Home Assistant](https://www.home-assistant.io/) is an open-source home automation platform that
emphasizes local control and user privacy.

EOS announces itself via mDNS. A Home Assistant integration that lists the service type
`_akkudoktor-eos._tcp.local.` in its manifest discovers it, see
[Network Discovery](#network-discovery).

(duetting-solution)=

### Home Assistant Resources

- Duetting's [EOS Home Assistant Addon](https://github.com/Duetting/ha_eos_addon).

## EOS Connect

[EOS connect](https://github.com/ohAnd/EOS_connect) uses `EOS` for energy management and optimization,
and connects to smart home platforms to monitor, forecast, and control energy flows.

:::{admonition} Note
:class: note
EOS Connect writes some of its own settings to the EOS configuration, with recent versions before
every optimization run. A value you change in EOSdash or with the REST API is then replaced. For
example:

- `optimization.interval_sec` is set from `eos.time_frame` of EOS Connect (default 3600). For
  15-minute intervals, set `eos.time_frame` to 900 and restart EOS Connect.
- `optimization.horizon_hours`, `optimization.terminal_value_mode` and
  `optimization.terminal_value_euro_per_kwh` are set to values that EOS Connect calculates.
- `feedintariff.direct_marketing_enabled` is set from the EOS Connect setting for discharging the
  battery to the grid.
:::
