#!/usr/bin/env python3
"""Wait for network before a scheduled job does anything that needs it.

launchd fires a missed job the moment the Mac wakes, which is usually seconds
before Wi-Fi reassociates and DNS starts resolving. That race cost a whole
evening's run: the 22:00 job crashed inside ChromeDriverManager ("Could not reach
host"), and the 23:30 digest died with gaierror and never sent.

A wake race clears in seconds, so a short bounded wait covers it. If the machine is
genuinely offline the caller should exit quietly and let the next scheduled slot
pick it up, rather than reporting a crash.
"""
import socket
import time

PROBES = (("8.8.8.8", 53), ("1.1.1.1", 53))
DNS_NAMES = ("smtp.gmail.com", "www.linkedin.com")


def online(timeout=3.0):
    """True when we have both a route out and working DNS.

    Both matter: on wake the route often comes up before the resolver does, and
    every caller here needs name resolution.
    """
    routed = False
    for host, port in PROBES:
        try:
            with socket.create_connection((host, port), timeout=timeout):
                routed = True
                break
        except OSError:
            continue
    if not routed:
        return False
    for name in DNS_NAMES:
        try:
            socket.getaddrinfo(name, 443)
            return True
        except OSError:
            continue
    return False


def wait_for_network(timeout=300, interval=10, log=print):
    """Block until online, or give up after `timeout` seconds. Returns True if online."""
    if online():
        return True
    log(f"[net] no connectivity — waiting up to {timeout}s (likely still waking)")
    deadline = time.time() + timeout
    while time.time() < deadline:
        time.sleep(interval)
        if online():
            log(f"[net] back online after {int(timeout - (deadline - time.time()))}s")
            return True
    log(f"[net] still offline after {timeout}s")
    return False


if __name__ == "__main__":
    print("online" if online() else "offline")
