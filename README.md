<p align="center"><img src="static/icon.svg" width="88" alt=""></p>

# Couchtarr Web

A small self-hosted dashboard for your \*arr stack: Radarr, Sonarr, Prowlarr, qBittorrent and Seerr. Downloads, import queue, upcoming releases, indexers, health and disk space on one page.

It is the web companion of [Couchtarr](https://github.com/mattygazzo/Couchtarr) for Android, and works without it.

![Dashboard, with made-up titles](docs/dashboard.png)

- **Read-only:** it shows the state of your services and changes nothing in them.
- **Your keys stay on the server:** the browser never talks to your services, and saved keys are never shown in full.
- **Light:** Python standard library only, no database, no external requests or telemetry.

## Install

Images are available for `linux/amd64` and `linux/arm64`. Download [`docker-compose.yml`](docker-compose.yml), then:

```sh
docker compose up -d
```

Open `http://your-server:8090`, choose a password and enter the address and API key of each service.

To reach the services by container name (`http://radarr:7878`), put the container on their Docker network, as shown in the comments of the compose file. Otherwise use their LAN address. If qBittorrent runs behind a VPN container such as gluetun, use that container's address (`http://gluetun:8080`).

The public IP on the dashboard is the one reported by qBittorrent, so it works with any VPN. Older qBittorrent versions don't report it.

> **Choose the password right after the first start.** Until one is set, the first person to open the page can choose it. To avoid that, set `COUCHTARR_PASSWORD` or `COUCHTARR_PASSWORD_FILE`.

## Configuration

| Variable | Default | Meaning |
|---|---|---|
| `REQUIRE_LOGIN` | not set | `true` or `false`: ask for the password on the dashboard too. When not set, the switch in Settings decides, and it starts off. The compose file sets `true`. |
| `COUCHTARR_PASSWORD` | not set | Initial password, at least 6 characters. Ignored once a password exists. |
| `COUCHTARR_PASSWORD_FILE` | not set | Same, read from a file such as a Docker secret. |
| `PORT` | `8090` | Port inside the container. |
| `SERVICE_TIMEOUT` | `6` | Seconds to wait for a service. |
| `ACCESS_LOG` | not set | Any value logs every request. |

Settings are kept in `/data/config.json`. If you use a bind mount instead of a volume, the folder must be writable by user id 1000.

## Forgot the password?

Run these on the server. They remove the password and sign out every browser; your services and API keys are kept:

```sh
docker exec couchtarr-web python server.py reset-password
docker restart couchtarr-web
```

Then open `http://your-server:8090/settings` **right away** and choose a new password, because until then anyone on your network can do it.

- **With Portainer:** open the container, then *Console* → *Connect* with `/bin/sh`, run `python server.py reset-password`, and restart the container.
- **If you set `COUCHTARR_PASSWORD` or `COUCHTARR_PASSWORD_FILE`:** the restart sets that password again, so you can log in with it. To use a different one, change the variable and recreate the container (`docker compose up -d`) after the reset.

## Security

Made for a home network: **don't expose it directly to the internet.** It speaks plain HTTP and has a single password. For remote access use a VPN, or a reverse proxy with HTTPS and its own authentication. The proxy must pass the original `Host` header, or saving and logging in will answer "forbidden".

Without `REQUIRE_LOGIN`, anyone who can open the page sees torrent names and your public or VPN IP address. API keys and passwords of your services are stored unencrypted in the `/data` volume, readable only by the container's user: protect its backups.

## Development

```sh
python3 -m unittest discover -s tests       # tests
python3 tests/fake_stack.py 9998            # fake services with made-up titles
DATA_DIR=./data python3 server.py           # the dashboard, on port 8090
docker build -t couchtarr-web .
```

To publish a version, update `VERSION` in `server.py` and push the matching tag, such as `v1.0.0`.

## License

[MIT](LICENSE). The bundled fonts, Inter and Space Grotesk, are under the [SIL Open Font License](licenses/). Written with the help of Claude Code. Not affiliated with Radarr, Sonarr, Prowlarr, qBittorrent or Seerr.
