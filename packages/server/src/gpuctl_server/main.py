"""`gpuctl-server` entry: load config, run uvicorn (single worker by design)."""

from __future__ import annotations

import logging
import sys


def main() -> None:
    import uvicorn

    from gpuctl_server.app import create_app
    from gpuctl_server.config import init_server_dir, load_config

    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s %(message)s")
    cfg = load_config(sys.argv[1] if len(sys.argv) > 1 else None)
    init_server_dir(cfg)
    log = logging.getLogger("gpuctl.server")
    log.info("starting gpuctl-server on %s:%d (data: %s)", cfg.host, cfg.port, cfg.data_dir)
    log.info("configured tokens: %s", [(t.name, t.scope) for t in cfg.tokens])
    app = create_app(cfg)
    # single worker by design: in-memory pub/sub is process-local (design §3)
    uvicorn.run(app, host=cfg.host, port=cfg.port, workers=1, reload=False)


if __name__ == "__main__":
    main()
