"""Run the MCP server over stdio: python -m mcp_server"""

from mcp_server.database import init_db, make_engine
from mcp_server.server import build_server
from settings import get_settings


def main() -> None:
    settings = get_settings()
    engine = make_engine(settings.database_url)
    init_db(engine)
    build_server(engine, settings).run()


if __name__ == "__main__":
    main()
