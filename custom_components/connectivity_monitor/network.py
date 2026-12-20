"""Network probe helpers for Connectivity Monitor."""

from __future__ import annotations

import asyncio
import logging
import socket
import time
from typing import Any

from homeassistant.core import HomeAssistant

from .const import (
    CONF_HOST,
    CONF_PORT,
    CONF_PROTOCOL,
    CONF_UDP_PAYLOAD,
    CONF_UDP_TIMEOUT,
    DEFAULT_PING_TIMEOUT,
    PROTOCOL_AD_DC,
    PROTOCOL_TCP,
    PROTOCOL_UDP,
)

try:
    import dns.resolver as dns_resolver

    HAVE_DNS = True
except ImportError:
    dns_resolver = None  # type: ignore[assignment]
    HAVE_DNS = False

_LOGGER = logging.getLogger(__name__)
_HOST_CACHE_TTL = 60


class NetworkProbe:
    """Encapsulate network host preparation and protocol probes."""

    def __init__(self, hass: HomeAssistant, dns_server: str) -> None:
        """Initialize the network probe state."""
        self.hass = hass
        self._dns_server = dns_server
        self._resolver = None
        self._resolved_ips: dict[str, str | None] = {}
        self._resolved_at: dict[str, float] = {}
        self._mac_addresses: dict[str, str | None] = {}
        self._mac_address_at: dict[str, float] = {}
        self._icmp_privileged: dict[str, bool | None] = {}
        self._icmp_import_failed = False
        self._udp_configuration_warnings: set[tuple[str, int]] = set()

    async def async_prepare_host(self, host: str) -> None:
        """Populate cached resolution and MAC data for a network host."""
        now = time.monotonic()
        if now - self._resolved_at.get(host, float("-inf")) >= _HOST_CACHE_TTL:
            self._resolved_ips[host] = await self._resolve_host(host)
            self._resolved_at[host] = now

        resolved_ip = self._resolved_ips.get(host)
        if resolved_ip and (
            now - self._mac_address_at.get(resolved_ip, float("-inf"))
            >= _HOST_CACHE_TTL
        ):
            self._mac_addresses[resolved_ip] = await self._get_mac_address(resolved_ip)
            self._mac_address_at[resolved_ip] = now

    async def async_update_target(self, target: dict[str, Any]) -> dict[str, Any]:
        """Probe a TCP/UDP/ICMP network target."""
        host = target[CONF_HOST]
        protocol = target[CONF_PROTOCOL]
        result: dict[str, Any] = {
            "connected": False,
            "latency": None,
            "resolved_ip": None,
            "mac_address": None,
        }

        if protocol == PROTOCOL_UDP and (
            CONF_UDP_PAYLOAD not in target or CONF_UDP_TIMEOUT not in target
        ):
            key = (host, target[CONF_PORT])
            if key not in self._udp_configuration_warnings:
                _LOGGER.warning(
                    "UDP target %s:%s requires configuration of a request and timeout",
                    *key,
                )
                self._udp_configuration_warnings.add(key)
            result["connected"] = None
            result["error"] = "udp_configuration_required"
            return result

        try:
            await self.async_prepare_host(host)
            resolved_ip = self._resolved_ips.get(host)
            if not resolved_ip:
                _LOGGER.error("Could not resolve hostname %s", host)
                return result

            result["resolved_ip"] = resolved_ip
            result["mac_address"] = self._mac_addresses.get(resolved_ip)

            if protocol in (PROTOCOL_TCP, PROTOCOL_AD_DC):
                latency = await self._async_test_tcp(resolved_ip, target[CONF_PORT])
            elif protocol == PROTOCOL_UDP:
                latency = await self._async_test_udp(
                    resolved_ip,
                    target[CONF_PORT],
                    target[CONF_UDP_PAYLOAD],
                    target[CONF_UDP_TIMEOUT],
                )
            else:
                latency = await self._async_icmp_ping(host, resolved_ip)

            if latency is not None:
                result["connected"] = True
                result["latency"] = round(latency, 2)

        except (OSError, TimeoutError) as err:
            _LOGGER.error(
                "Update failed for %s:%s (%s): %s",
                host,
                target.get(CONF_PORT, "N/A"),
                protocol,
                err,
            )
            return result
        else:
            return result

    async def _async_test_tcp(self, resolved_ip: str, port: int) -> float | None:
        """Open a TCP connection and return latency in milliseconds."""
        try:
            start_time = self.hass.loop.time()
            _reader, writer = await asyncio.wait_for(
                asyncio.open_connection(resolved_ip, port),
                timeout=5,
            )
            latency = (self.hass.loop.time() - start_time) * 1000
            writer.close()
            await writer.wait_closed()
        except (OSError, TimeoutError) as err:
            _LOGGER.debug("TCP connection failed for %s:%s: %s", resolved_ip, port, err)
            return None
        else:
            return latency

    async def _async_test_udp(
        self, resolved_ip: str, port: int, payload: str, timeout: float
    ) -> float | None:
        """Send a UDP request and measure the time until a response arrives."""
        try:
            request = bytes.fromhex(payload)
            family = socket.AF_INET6 if ":" in resolved_ip else socket.AF_INET
            loop = asyncio.get_running_loop()
            with socket.socket(family, socket.SOCK_DGRAM) as sock:
                sock.setblocking(False)

                async def exchange() -> float:
                    await loop.sock_connect(sock, (resolved_ip, port))
                    start_time = loop.time()
                    await loop.sock_sendall(sock, request)
                    await loop.sock_recv(sock, 65535)
                    return (loop.time() - start_time) * 1000

                return await asyncio.wait_for(exchange(), timeout=timeout)
        except ValueError as err:
            _LOGGER.error("Invalid UDP request for %s:%s: %s", resolved_ip, port, err)
            return None
        except (OSError, TimeoutError) as err:
            _LOGGER.debug("UDP probe failed for %s:%s: %s", resolved_ip, port, err)
            return None

    async def _async_icmp_ping(self, host: str, ip_address: str) -> float | None:
        """Ping a host using Home Assistant's built-in ICMP approach."""
        try:
            from icmplib import (  # noqa: PLC0415
                NameLookupError,
                SocketPermissionError,
                async_ping,
            )
        except ImportError as err:
            if not self._icmp_import_failed:
                _LOGGER.error(
                    "ICMP support is unavailable because icmplib is not installed. "
                    "Restart Home Assistant so the updated integration requirements can be installed: %s",
                    err,
                )
                self._icmp_import_failed = True
            return None

        privileged = self._icmp_privileged.get(host, True)
        try:
            response = await async_ping(
                ip_address,
                count=2,
                timeout=DEFAULT_PING_TIMEOUT,
                privileged=privileged,
            )
        except SocketPermissionError:
            if privileged is True:
                _LOGGER.debug(
                    "ICMP raw socket not permitted for %s, retrying unprivileged",
                    ip_address,
                )
                self._icmp_privileged[host] = False
                return await self._async_icmp_ping(host, ip_address)

            _LOGGER.debug("ICMP socket permission denied for %s", ip_address)
            return None
        except NameLookupError:
            _LOGGER.debug("ICMP lookup failed for %s", ip_address)
            return None
        except (OSError, RuntimeError) as err:
            _LOGGER.debug("ICMP ping failed for %s: %s", ip_address, err)
            return None

        self._icmp_privileged[host] = privileged
        if not response.is_alive or response.avg_rtt is None:
            return None

        return float(response.avg_rtt)

    async def _get_mac_address(self, ip: str) -> str | None:
        """Get MAC address for an IP by reading the kernel ARP table.

        Reads /proc/net/arp directly (available on every Linux/HA container)
        without shelling out to an external binary.
        """
        def _read_arp_table(target_ip: str) -> str | None:
            try:
                with open("/proc/net/arp", encoding="utf-8") as fh:
                    for line in fh:
                        parts = line.split()
                        # Format: IP HW_type Flags HW_address Mask Device
                        if len(parts) >= 4 and parts[0] == target_ip:
                            mac = parts[3]
                            # Skip incomplete/empty entries
                            if mac and mac != "00:00:00:00:00:00":
                                return mac.upper()
            except OSError:
                pass
            return None

        try:
            mac = await self.hass.async_add_executor_job(_read_arp_table, ip)
            if mac:
                return mac
            _LOGGER.debug("No MAC address found in ARP table for IP %s", ip)
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug("Error reading ARP table for %s: %s", ip, err)
        return None

    async def _get_resolver(self):
        """Get a DNS resolver in executor."""
        if not HAVE_DNS or dns_resolver is None:
            return None

        resolver_module = dns_resolver

        if self._resolver is None:

            def _create_resolver():
                resolver = resolver_module.Resolver()
                resolver.nameservers = [self._dns_server]
                resolver.timeout = 2
                resolver.lifetime = 4
                return resolver

            self._resolver = await self.hass.async_add_executor_job(_create_resolver)

        return self._resolver

    async def _resolve_host(self, hostname: str) -> str | None:
        """Resolve hostname to IP address using configured DNS server."""
        try:
            try:
                socket.inet_pton(socket.AF_INET, hostname)
            except (OSError, ValueError):
                pass
            else:
                return hostname

            try:
                socket.inet_pton(socket.AF_INET6, hostname)
            except (OSError, ValueError):
                pass
            else:
                return hostname

            resolver = await self._get_resolver()
            if resolver is None:
                _LOGGER.debug("DNS resolver unavailable for host %s", hostname)
                return None

            def _do_resolve():
                try:
                    answers = resolver.resolve(hostname, "A")
                    if answers:
                        return str(answers[0])
                except Exception as err:  # noqa: BLE001
                    _LOGGER.debug("DNS resolution failed: %s", err)
                    return None
                else:
                    return None

            result = await self.hass.async_add_executor_job(_do_resolve)

            if result:
                _LOGGER.debug(
                    "Resolved %s to %s using DNS server %s",
                    hostname,
                    result,
                    self._dns_server,
                )
                return result

            _LOGGER.warning(
                "Could not resolve %s using DNS server %s",
                hostname,
                self._dns_server,
            )
        except (OSError, RuntimeError) as err:
            _LOGGER.error("Error resolving hostname %s: %s", hostname, err)
            return None
        return None
