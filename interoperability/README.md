# Local tool and agent transports

These optional transports call the same compute estimator, demo CRM lookup and incident-triage specialist as the example app. The default app calls those components in-process to avoid idle servers and network round trips. Run these demos from the appkit directory.

## MCP over stdio

Configure an MCP client with the appkit directory as its working directory, its Python interpreter as the executable, and the arguments `-m interoperability.mcp_stdio`. The server uses UTF-8, newline-delimited JSON-RPC and reserves stdout for responses. It negotiates protocol revision `2025-11-25` or `2025-06-18`; an unsupported client revision receives the preferred revision and the client decides whether to continue. Tool use begins after `initialize` and `notifications/initialized`. The server advertises `tools` and supports `ping`, `tools/list` and `tools/call`. Each frame is limited to 16 KiB. Client and server exchange synthetic CRM data or user-supplied pricing inputs. [MCP lifecycle](https://modelcontextprotocol.io/specification/2025-11-25/basic/lifecycle) · [MCP transports](https://modelcontextprotocol.io/specification/2025-11-25/basic/transports) · [MCP tools](https://modelcontextprotocol.io/specification/2025-11-25/server/tools)

The independent MCP Python SDK 1.29.0 passed an end-to-end session that initialized the subprocess, listed its tools and called the compute estimator. The independent test runs when the SDK is installed. The server itself uses the Python standard library. [MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk)

## A2A over authenticated loopback HTTP

For a self-contained demo, run the following command. It creates a temporary authenticated peer, sends a message, prints the response, and closes the listener.

```sh
python -m interoperability.a2a_http demo --severity P2
```

To run separate processes, provide both with the same secret through the `FACTORY_PEER_TOKEN` environment variable. The server accepts at least 32 ASCII letters or digits. Start the server with `python -m interoperability.a2a_http serve --port 8766`. When the listener is ready, run `python -m interoperability.a2a_http send --port 8766 --severity P2` from the client process. The benchmark generates its own token in memory.

The public discovery card lives at `GET /.well-known/agent-card.json`. The service binds only to IPv4 loopback. The send client discovers the card, verifies the fixed local endpoint and attaches a bearer token to `POST /a2a`. The server rejects browser-origin requests. A local traffic observer with sufficient host privileges can read loopback HTTP traffic. The demo is intended for a trusted machine.

The pinned A2A 0.3.0 JSON-RPC profile implements synchronous `message/send`. Its skill accepts a user Message carrying a UUID `messageId` and one text part with severity P1, P2 or P3. It returns a terminal agent Message with its own UUID and a single draft text part. Long-running Tasks, Artifacts, push notifications, subscriptions, external discovery, multiple peers, and A2A 1.0 bindings are outside this adapter. Interoperability verification used the included HTTP client. The project reports no A2A certification. [A2A 0.3 specification](https://a2a-protocol.org/v0.3.0/specification/)

## Reproduce the measurements

```sh
python -m unittest discover -s tests -p test_protocol_wire.py -v
python -m benchmarks.protocol_cases --output results --repeats 5
```

The JSON report contains all tool inputs, peer prompts, answers, disabled-peer results and timing samples. For each A2A sample the server is already running; the client performs discovery and send on separate new connections. MCP timing includes interpreter startup, initialization, tool discovery, two invocations and process exit.
