"""Entry point for the self-contained CLI shipped in desktop resources."""
import os
import sys

if sys.argv[1:2] == ["__terminal__"]:
    from freehand.terminal_child import main
    main()
elif sys.argv[1:2] == ["__acp_mcp__"]:              # a session MCP worker of `freehand acp` (acp_mcp.Slot)
    from freehand.acp_mcp import main
    main()
else:
    from freehand.runtime.tls import system_ca_file
    ca_file = system_ca_file(bundled=True)
    if ca_file:
        os.environ["SSL_CERT_FILE"] = ca_file

    from freehand.cli import main
    raise SystemExit(main())
