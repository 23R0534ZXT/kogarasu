"""Local TCP ingress for Host on a Docker internal network.

An internal-only container cannot publish ports. This unprivileged relay has
no evidence mounts, exposes one port, and forwards bytes exclusively to the
designated Host on the private Docker network. It is not an HTTP forward proxy.
"""

import asyncio
import sys


async def copy(reader, writer):
    while chunk := await reader.read(65536):
        writer.write(chunk)
        await writer.drain()
    if writer.can_write_eof():
        writer.write_eof()


async def relay(client_reader, client_writer, upstream):
    server_writer = None
    try:
        server_reader, server_writer = await asyncio.wait_for(
            asyncio.open_connection(upstream, 8080), timeout=5
        )
        await asyncio.gather(
            copy(client_reader, server_writer),
            copy(server_reader, client_writer),
        )
    except (OSError, TimeoutError):
        pass
    finally:
        client_writer.close()
        if server_writer is not None:
            server_writer.close()


async def main(upstream):
    async def handle(reader, writer):
        await relay(reader, writer, upstream)

    server = await asyncio.start_server(handle, "0.0.0.0", 8080)
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1]))
