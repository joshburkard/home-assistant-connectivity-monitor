# Connectivity Monitor

Connectivity Monitor is a custom Home Assistant integration for monitoring
network services, webpages, and devices already known to Home Assistant. It
provides status sensors, summary counters, optional alerts, and a dashboard card.

## Contents

- [Connectivity Monitor](#connectivity-monitor)
  - [Contents](#contents)
  - [Features](#features)
  - [Installation](#installation)
    - [Home Assistant Marketplace](#home-assistant-marketplace)
    - [Manual installation](#manual-installation)
  - [Add and configure monitors](#add-and-configure-monitors)
    - [Network devices](#network-devices)
      - [UDP requests](#udp-requests)
    - [WebPages](#webpages)
    - [Zigbee, Matter, ESPHome, and Bluetooth](#zigbee-matter-esphome-and-bluetooth)
    - [Modify or remove monitors](#modify-or-remove-monitors)
  - [Alerts](#alerts)
  - [Summary sensors](#summary-sensors)
  - [Dashboard card](#dashboard-card)
  - [Troubleshooting](#troubleshooting)
  - [Credits](#credits)

## Features

| Monitor | What it checks |
| --- | --- |
| Network | TCP ports, UDP request/response, ICMP ping, and Active Directory domain controller ports |
| WebPage | HTTP(S) reachability, DNS, optional response text, and HTTPS certificates |
| Zigbee | Activity of devices registered with ZHA |
| Matter | Availability of entities belonging to a Matter device |
| ESPHome | Availability of registered ESPHome devices |
| Bluetooth | Presence of devices discovered by Home Assistant's Bluetooth scanners |

You can configure delayed notifications and automation or script actions, view
per-device and per-service sensors, and use summary sensors to count affected
devices. Network targets support IP addresses or hostnames and a configurable
DNS server.

## Installation

### Home Assistant Marketplace

Home Assistant 2026.11 and newer includes [Marketplace](https://www.home-assistant.io/integrations/marketplace/),
which replaces HACS. You must be a Home Assistant administrator to use it.

1. Open **Settings > Marketplace** and search for **Connectivity Monitor**.
2. Open **Connectivity Monitor** and select **Install**.
3. Follow the setup flow if it opens. Otherwise, go to **Settings > Devices &
   services**, select **Add integration**, and search for **Connectivity Monitor**.
4. Follow any Home Assistant restart prompt. Restart after integration updates
   and hard-refresh your browser if the dashboard card does not update.

Home Assistant 2026.10 and older can use [HACS](https://hacs.xyz/docs/marketplace/):
find and install **Connectivity Monitor**, restart Home
Assistant, and add **Connectivity Monitor** under **Devices & services**.

### Manual installation

1. Download `connectivity_monitor.zip` from the
   [latest release](https://github.com/joshburkard/home-assistant-connectivity-monitor/releases).
2. Extract its contents into
   `<config>/custom_components/connectivity_monitor/`, where `<config>` is your
   Home Assistant configuration directory. `manifest.json` should be directly
   inside that folder.
3. Restart Home Assistant, then add **Connectivity Monitor** under **Settings >
   Devices & services**.

## Add and configure monitors

After installation, choose a device type in the Connectivity Monitor setup
flow and complete its settings. To add another target later, use **Settings >
Devices & services > Add integration**, select **Connectivity Monitor** again,
and choose the device type. Targets of the same type share a monitor entry.

When prompted, choose a polling interval from 5 to 300 seconds; the default is
300 seconds. Network hostname lookups use the configured IPv4 DNS server,
defaulting to `1.1.1.1`. New monitor entries inherit settings from an existing
entry when available. Change an entry's settings through **Configure > General
Settings > Modify General Settings**.

For each monitor, you can optionally enable notifications and select an
automation or script action. See [Alerts](#alerts) for details.

### Network devices

1. Choose **Network Device** and enter an IP address or hostname and an optional
   device name.
2. Select a protocol:
   - **TCP**: opens a connection to the specified port.
   - **UDP**: sends a configured request and waits for a reply; see
     [UDP monitoring](#udp-monitoring).
   - **ICMP**: pings the host.
   - **Active Directory DC**: creates TCP checks for ports 88, 139, 389, 445,
     464, 636, 3268, and 3269.
3. Enter a port for TCP or UDP, configure optional alerts, and complete any DNS
   and interval prompts.

Network setup checks whether the target is reachable. For an Active Directory
target, at least one of the configured ports must respond during setup.

Each network service has a diagnostic sensor. A device's **Overall Status**
is **Connected** when all its checks succeed, **Partially Connected** when some
succeed, and **Disconnected** when none succeed. Sensor attributes can include
latency, resolved IP address, and MAC address when available.

### UDP monitoring

UDP checks send a service-specific request and require a reply from the
configured host and port. Enter the request as hexadecimal bytes and choose a
timeout from 0.1 to 30 seconds; the default is 5 seconds. For example:

| Service | Port | Request (hexadecimal) |
| --- | --- | --- |
| UDP echo server (`ping`) | `9999` | `70696e67` |
| DNS A query for `example.com` | `53` | `123401000001000000000000076578616d706c6503636f6d0000010001` |

The DNS example requires a DNS server listening on the configured host; port
9999 requires a running echo service. Use a request appropriate for your service.

**Any response datagram counts as connected; its contents are not validated.**
For example, even a DNS `REFUSED` response counts. A timeout does not prove a
port is closed: the service may ignore the request, or a firewall may filter the
traffic. Protocols requiring dynamic or authenticated requests may not work
with a fixed payload. UDP latency measures the time from sending the request
until receiving a reply.

If setup reports that it cannot reach the target, check the host, port, request,
timeout, and firewall rules in both directions.

Existing UDP checks created before request configuration was added must be
updated under **Configure > Configure UDP Checks**. Until then, their sensor
and their device's overall sensor show **Configuration Required** and are
excluded from network port and device summary counts. Other checks continue
running, but overall outage alerts for that device are suspended until all its
UDP checks are configured.

#### Test with Windows PowerShell

On a Windows computer, open PowerShell and run this temporary UDP echo server:

```powershell
$udp = [System.Net.Sockets.UdpClient]::new(9999)
$remote = [System.Net.IPEndPoint]::new([System.Net.IPAddress]::Any, 0)
try {
    while ($true) {
        $data = $udp.Receive([ref]$remote)
        Write-Host "Received $($data.Length) bytes from $($remote.Address):$($remote.Port)"
        [void]$udp.Send($data, $data.Length, $remote)
    }
} finally {
    $udp.Close()
}
```

Keep the window open and configure a UDP monitor with the Windows computer's
LAN IP address, port `9999`, request `70696e67`, and a timeout of 2 seconds.
Allow inbound UDP traffic on port 9999 from Home Assistant through Windows
Firewall. Use this test only on a trusted network; do not expose the echo
server to the internet.

The window logs received datagrams. Press **Ctrl+C** to stop the server; the
monitor should then report a timeout or connection failure.

### WebPages

Choose **WebPage** and enter an absolute HTTP or HTTPS URL. Optionally enter
case-sensitive text to find in the raw response body and set the certificate
warning threshold in days (default 30; 0 disables advance warnings). Currently
unhealthy pages can be added. URLs with credentials or fragments are rejected;
authentication is not currently configurable.

The **Overall Status** sensor is **Connected** when system DNS resolves the
hostname, the final HTTP response is 2xx, any configured text is present, and
all HTTPS redirect-hop certificates are trusted and valid. A valid certificate
inside the warning threshold remains connected if the other checks pass.

| Sensor | What it reports |
| --- | --- |
| DNS Status | Resolved or Failed, with resolved IP addresses |
| WebPage Reachable | Reachable or Unreachable, with HTTP status and request errors |
| Content Status | Found, Missing, Error, or Not Checked; only created when text is configured |
| Certificate Status | Valid, Expiring Soon, Invalid, or Error; HTTPS only |
| Certificate Days Remaining | Days until expiry; HTTPS only |
| Response Time | HTTP request and optional body-read time in milliseconds |

Checks are independent, and overall attributes expose failure reasons. Only
Overall Status triggers the configured outage alerts. Certificate expiry
warnings do not trigger outage alerts; use the certificate sensor or
expiring-certificates summary counter for renewal automations.

WebPage checks use Home Assistant's system DNS, not the custom network DNS
setting. They use a 5-second DNS timeout, a 15-second HTTP timeout, up to 10
redirects, and separate verified TLS connections with a 10-second timeout each.
Text checks inspect up to 2 MiB of decoded response bytes; oversized or
undecodable content makes the check unhealthy. JavaScript is not executed.

To edit a page, use **Configure > Modify WebPage Checks and Alerts**.

### Zigbee, Matter, ESPHome, and Bluetooth

Choose the device type and select a device already discovered or registered by
the corresponding Home Assistant integration. Enter an optional name and alert
settings. Status sensors generally appear in the device's **Diagnostics**
section.

- **Zigbee (ZHA):** activity is based on the device's last-seen time. Set the
  inactivity timeout from 5 to 1,440 minutes; the default is 60 minutes.
- **Matter:** a device is active when at least one enabled Matter entity is
  available.
- **ESPHome:** a connectivity entity takes precedence when present; otherwise,
  status uses the availability of the registered device's entities.
- **Bluetooth:** status uses Home Assistant's Bluetooth discovery and presence
  information. Available attributes can include RSSI and scanner details.

If a device is missing from the selector, first confirm that the relevant
integration or Bluetooth scanner has discovered it.

### Modify or remove monitors

Under **Settings > Devices & services**, open the relevant Connectivity Monitor
entry and select **Configure**. Depending on the entry type, you can change
alerts, rename network devices, edit UDP or WebPage checks, remove a device or
individual network sensor, and change general settings.

## Alerts

Enable notifications and/or an automation or script action when adding a
monitor, or edit them later under **Configure**. Notification services and
actions must already exist in Home Assistant to appear in the selectors.

Notification delay defaults to 15 minutes; action delay defaults to 30
minutes. Recovery is confirmed after the healthy state remains stable for 60
seconds. Network and WebPage alerts use overall status; device-type monitors
use their activity status. See the [automation example](doc/automation-example.md)
for an event-based action.

## Summary sensors

The managed **Summary** entry groups counter sensors on the **Connectivity
Monitor Summary** device. They reuse monitor data rather than running extra
probes. Open a counter's more-info dialog to see its `affected_devices`
attribute, which lists the devices or checks included in the count.

Network device counts group checks by host; port counts identify individual
protocols and ports. WebPage counters count each URL once as connected or
disconnected. A separate **WebPage Expiring Certificates** counter includes
valid certificates within the warning threshold; expired, invalid, and unknown
certificates are excluded. The summary entry has no editable monitor settings.

Existing counter entity IDs and custom names are preserved on upgrade. Counters
update as monitors refresh, are added, or are removed.

## Dashboard card

Add the **Connectivity Monitor** card to a dashboard using the card editor.
Choose a device type and status filter, or use a mixed **Device List**. Expand
devices to see their individual sensors. For WebPages, the header shows overall
health and the rows show the available checks.

For example:

```yaml
type: custom:connectivity-monitor-card
device_type: WebPage
status_filter: All
```

The integration attempts to register its dashboard resource automatically. If
it is unavailable, add `/connectivity_monitor/connectivity_monitor_card.js` as
a JavaScript module in your dashboard resources and reload the browser.

![Connectivity Monitor card configuration](images/example-003.png)
![Connectivity Monitor card filter configuration](images/example-004.png)
![Connectivity Monitor dashboard card](images/example-001.png)
![Connectivity Monitor device view](images/example-002.png)

## Troubleshooting

- **Network setup cannot connect:** confirm the address, DNS server, port, and
  firewall rules. A UDP service must reply to the configured request.
- **A device is not listed:** check that ZHA, Matter, ESPHome, or Bluetooth has
  discovered or registered it in Home Assistant.
- **A UDP sensor shows Configuration Required:** edit its request and timeout
  under **Configure > Configure UDP Checks**.
- **The card or its latest changes are missing:** restart Home Assistant after
  an update, hard-refresh the browser, and check dashboard resources.

For bugs and feature requests, open an [issue](https://github.com/joshburkard/home-assistant-connectivity-monitor/issues).
See the [change log](changelog.md) for release history.

## Credits

This custom integration was created with assistance from AI. Icon and
logo by [Freepik - Flaticon](https://www.flaticon.com/free-icons/electronics).
