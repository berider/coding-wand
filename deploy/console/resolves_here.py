#!/usr/bin/python3 -I
"""Does a host name resolve to this machine? Asked by deploy/console/install.sh before a certificate is requested.

    resolves_here.py NAME [PUBLIC_ADDRESS ...]

"This machine" is every address on its interfaces (`ip -o addr show`) and the public addresses given: a cloud
server's public IPv4 is usually translated on the way and is on no interface, so you name it
(`install.sh --public-address`). Exit status 0: every address of the name is one of this machine's. 1: the name
has no address, or one that is not this machine's. 2: could not tell (a bad argument, no `ip`).
One line is printed, with counts by family and never an address; when the check fails it says what to pass
and where that value is found.
"""
from __future__ import annotations

import ipaddress
import socket
import subprocess
import sys

Address = ipaddress.IPv4Address | ipaddress.IPv6Address


def parse(text: str) -> Address | None:
    try:
        return ipaddress.ip_address(text.split("%", 1)[0].split("/", 1)[0])
    except ValueError:
        return None


def addresses_of(name: str) -> set[Address]:
    found: set[Address] = set()
    for family in (socket.AF_INET, socket.AF_INET6):
        try:
            infos = socket.getaddrinfo(name, 443, family, socket.SOCK_STREAM)
        except OSError:
            continue
        found.update(address for address in (parse(info[4][0]) for info in infos) if address is not None)
    return found


def interface_addresses(listing: str) -> set[Address]:
    mine: set[Address] = set()
    for line in listing.splitlines():
        words = line.split()
        for index, word in enumerate(words[:-1]):
            if word in ("inet", "inet6"):
                address = parse(words[index + 1])
                if address is not None:
                    mine.add(address)
    return mine


def judge(found: set[Address], mine: set[Address], given: set[Address] | frozenset[Address] = frozenset()) -> tuple[int, str]:
    if not found:
        return 1, ("the name has no address yet. Make a DNS record for it that points to this machine. If you made one "
                   "just now, wait a few minutes until this machine sees it")
    elsewhere = found - mine - given
    if elsewhere:
        counted = ((version, sum(1 for address in elsewhere if address.version == version)) for version in (4, 6))
        families = " and ".join(f"{count} IPv{version}" for version, count in counted if count)
        text = f"the name has addresses that are not on this machine's interfaces: {families}, of {len(found)} in all"
        if given:
            text += f". They aren't the ones given with --public-address either (given: {len(given)})"
        return 1, (text + ". If the name's DNS record is right, this server's public address is translated before it "
                   "reaches the machine. That's usual for a cloud server's IPv4 address, and the interfaces then "
                   "show a private one. Run this again with --public-address ADDR, where ADDR is the address in the "
                   "DNS record, which is also the public address your provider shows for this server. If the record "
                   "leads somewhere else, correct it")
    named = len((found & set(given)) - mine)
    return 0, (f"every address of the name is this machine's (addresses: {len(found)}"
               + (f", given with --public-address: {named}" if named else "") + ")")


def main(argv: list[str]) -> int:
    if not argv:
        print("usage: resolves_here.py NAME [PUBLIC_ADDRESS ...]", file=sys.stderr)
        return 2
    given = [parse(word) for word in argv[1:]]
    if None in given:
        print("--public-address needs an IP address, and what you gave isn't one")
        return 2
    try:
        listing = subprocess.run(["ip", "-o", "addr", "show"], capture_output=True, text=True, timeout=10,
                                 check=True).stdout
    except (OSError, subprocess.SubprocessError):
        print("this machine's addresses could not be listed (ip -o addr show failed)")
        return 2
    status, text = judge(addresses_of(argv[0]), interface_addresses(listing), set(given))
    print(text)
    return status


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
