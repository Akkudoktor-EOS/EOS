% SPDX-License-Identifier: Apache-2.0
(update-page)=

# Update Guide

This guide explains how to update AkkudoktorEOS to a newer version.

- Updating from Source (M1)
- Updating from Release Package (M2)
- Updating Docker Installation (M3)
- Updating Docker Compose Installation (M4)
- Updating Home Assistant Add-on Installation (M5)

Choose the section based on how you originally [installed EOS](install-page).

:::{admonition} Tip
:class: Note
If you need to revert instead, see the see the [Revert Guideline](revert-page).
:::

## Updating from Source (M1)

```{eval-rst}
.. tabs::

  .. tab:: Windows

     .. code-block:: powershell

        git pull origin main
        uv sync --extra dev

  .. tab:: Linux

     .. code-block:: bash

        git pull origin main
        uv sync --extra dev
```

Restart EOS normally.

## Updating from Release Package (M2)

1. Download new release
2. Extract to a new directory
3. Recreate virtual environment & reinstall dependencies
4. Optionally remove previous directory

Follow steps from [Installation from Release Package (GitHub) (M2)](install-page).

## Updating Docker Installation (M3)

% At the first stable release after 0.4.2, remove this note and restore :latest below.
Until the first stable release after 0.4.2, use the commands below to move an existing installation
from `latest` to `main` or to update an installation already on `main`. If you run an older stable
release, use `0.4.2` wherever these commands use `main`. If you already run `0.4.2`, wait for a
newer stable release. See the [note in the install guide](#docker-latest-note).

Your data is in the volume that is mounted at `/data`. Check its name before you remove the container:

```bash
docker inspect --format '{{json .Mounts}}' akkudoktoreos
```

A long random name means that the container was started without `-v`. The next container would not use
this volume and start without configuration and measurements. Copy the data to the volume `eos-data`
once, before `docker rm`. Stop the container first: EOS saves its state at the stop, and a copy of a
database in use can be inconsistent. `-t 60` gives EOS the time for it; without it Docker ends a
container that was started without `--stop-timeout` after 10 seconds.

```bash
docker stop -t 60 akkudoktoreos
docker run --rm --volumes-from akkudoktoreos -v eos-data:/new --user root \
  akkudoktor/eos:main cp -a /data/. /new/
```

Then replace the container:

```bash
docker pull akkudoktor/eos:main
docker stop -t 60 akkudoktoreos
docker rm akkudoktoreos
```

Start the container again using your normal `docker run` command with `akkudoktor/eos:main` and the
same volume or directory for `/data` as before. If you copied the data, use `-v eos-data:/data`.

## Updating Docker Compose Installation (M4)

1. Stop & remove existing container

   ```bash
   docker stop akkudoktoreos
   docker rm akkudoktoreos
   ```

2. Update source (if using source checkout) — see M1 or M2
3. Rebuild & start

   ```bash
   docker compose up --build
   ```

   On Windows, use `docker compose build` and then `.\docker-compose.ps1`, which sets the data
   directory of the host.

## Verify Docker Update (M3/M4)

Check logs:

```bash
docker logs akkudoktoreos
```

Then visit:

- API: [http://localhost:8503/docs](http://localhost:8503/docs)
- UI: [http://localhost:8504](http://localhost:8504)

## Updating Home Assistant Add-on Installation (M5)

1. Open 'Home Assistant' and navigate to 'Settings → Add-ons'.
2. Select the 'Akkudoktor-EOS' add-on from your installed add-ons.
3. If an update is available, click 'Update'.
4. Wait for the update process to finish, then restart the add-on if prompted.

Before you update from EOS 0.4.2 or older: the add-on no longer publishes the port `8503` in your network,
unless you saved its network settings before.
Change the address of EOS in your integrations to `http://ec9bffb2-eos:8503` first, see
[](#server-api-addon-port).

If you installed Akkudoktor-EOS from a custom repository and no update appears, open the Add-on
Store, click the '⋮' menu in the top right, and choose 'Reload' to refresh the repository.

## Backup Recommendation

Before updating, back up your config:

```bash
EOS.config.json
```

EOS also maintains internal configuration backups.
