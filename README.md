# MysqlMonitor

An innotop/mytop-inspired MySQL monitor with a classic NetWare-style interface.

The first screen shows active MySQL connections, queries per second, dirty
InnoDB buffer-pool pages, server uptime, replication lag, and a catch-up
estimate, plus the longest-running InnoDB transaction's user, age, and current
SQL. Uptime is at the top-left. It can read from a local MySQL server over its
Unix socket or connect to a remote server over TCP.

MysqlMonitor can monitor up to two servers at the same time. Enter the first
server in **Host 1** and optionally a second in **Host 2**. Metrics are grouped
by type, with one row per server in each metric box; server connection status
and transaction details are grouped separately. Port, username, password, and
TLS settings are shared, and each server is polled independently.

The screensaver blanks the dashboard after 60 seconds of inactivity by
default. Set **Screensaver After (Sec)** to a value from 1 to 3600, or 0 to
disable it. Press a key or move/click the mouse to return to the dashboard. Its
NetWare-style screensaver shows a QPS snake per server, plus replication-lag
and catch-up snakes when those values are available. Each snake's length and
speed scale with its metric. Each server/metric pair has its own distinct
color, and the summary at the top identifies each server's values. Set
`MYSQL_SCREENSAVER_SECONDS` to prefill the timeout setting on startup.

## Debian 13 package

The Debian packaging configuration targets Debian 13 (trixie). From the
repository root, install the build tools and create the package:

```sh
sudo apt install dpkg-dev debhelper python3-tk
dpkg-buildpackage -us -uc -b
```

Install the resulting package and its runtime dependencies with:

```sh
sudo apt install ../mysqlmonitor_0.1.0-1_all.deb
```

## Screenshots

The examples below use sample values and hostnames.

### Dashboard

![MysqlMonitor dashboard showing grouped metrics for two servers](screenshots/dashboard.png)

### Screensaver

![MysqlMonitor NetWare-style screensaver with per-server, per-metric snakes](screenshots/screensaver.png)

## Run

Python 3.10 or later, Tkinter, and the PyMySQL package are required. On Debian
or Ubuntu, install the GUI and virtual-environment support, then run:

```sh
sudo apt install python3-tk python3-venv
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
python mysqlmonitor.py
```

For remote servers, pass one or both hostnames on the command line:

```sh
python mysqlmonitor.py --host db-one.example --host-2 db-two.example
```

`--host` (also accepted as `--host-1`) fills Host 1; `--host-2` fills Host 2.
Either option overrides its corresponding `MYSQL_HOST` environment variable.

Leave **Host 1** blank to use the local Unix socket. Leave **Host 2** blank to
monitor only one server. Enter hostnames or IPs and port (3306 by default) to
connect over TCP; the password field is masked.
Remote connections use TLS with certificate and hostname verification by
default. Uncheck **Use TLS** to disable encryption (not recommended). The
system's trusted certificate authorities are used by default; set `MYSQL_SSL_CA`
to a CA certificate file when your server uses a private CA.
The server must allow TCP connections from this machine, and its certificate
must be valid for the hostname or IP entered.

Connection fields can also be prefilled with `MYSQL_HOST`, `MYSQL_HOST_2`,
`MYSQL_PORT`, `MYSQL_USER`, and `MYSQL_PASSWORD`. For local socket connections,
`MYSQL_SOCKET` sets the socket path. Otherwise MysqlMonitor checks common local
socket paths and defaults to the current operating-system username. The same
MySQL account is used for both servers and needs permission to read global
server status.

Replication lag uses `Seconds_Behind_Source` (or the legacy
`Seconds_Behind_Master`) and displays N/A when no replica status is available.
The catch-up estimate is based on lag reduction between samples; it is shown
only while lag is falling, and requires at least two samples. The account also
needs permission to read replica status.
Viewing other users' transactions may also require the MySQL `PROCESS`
privilege.

## Tests

```sh
python3 -m unittest
```
