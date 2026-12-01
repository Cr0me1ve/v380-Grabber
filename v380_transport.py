"""Use a private SOCKS egress for a receiver without changing host routes."""

from dataclasses import dataclass
import re


@dataclass(frozen=True)
class SocksEgress:
    host: str
    port: int

    @classmethod
    def parse(cls, address):
        match = re.fullmatch(r"([A-Za-z0-9.-]+):([0-9]{1,5})", address)
        if not match or not 1 <= int(match[2]) <= 65535:
            raise ValueError("Invalid SOCKS egress address")
        return cls(match[1], int(match[2]))

    def connect(self, address, timeout, source_address=None):
        import socks

        return socks.create_connection(
            address, timeout=timeout, source_address=source_address, proxy_type=socks.SOCKS5,
            proxy_addr=self.host, proxy_port=self.port, proxy_rdns=True,
        )

    def attach(self, connection):
        # Leave HTTP and TLS handling with the standard library, including SNI.
        connection._create_connection = self.connect
        return connection
