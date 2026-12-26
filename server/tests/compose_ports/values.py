"""The values of DERBYNET_HTTPS_PORT that record.sh asks Docker Compose about
and tests/test_compose_ports.py asks the settings about: each seed, with each
printable character put in at each place, and with each of its characters
taken out."""

SEEDS = (
    "8443",
    "127.0.0.1:8443",
    "[::1]:8443",
    "0",
    "8443-8450",
    "8443-8443",
    "::1",
    "127.0.0.1",
    "65535",
)


def values() -> list[str]:
    found = set(SEEDS)
    for seed in SEEDS:
        for place in range(len(seed) + 1):
            before, after = seed[:place], seed[place:]
            found |= {before + chr(code) + after for code in range(32, 127)}
            found.add(before + after[1:])
    return sorted(found)
