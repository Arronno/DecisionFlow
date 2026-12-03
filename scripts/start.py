"""One-command local startup with explicit setup and supervised child processes."""

import argparse
import asyncio
import os
import secrets
import shutil
import signal
from contextlib import suppress
from pathlib import Path

from dotenv import dotenv_values
from sqlalchemy.engine import URL, make_url

from decisionflow.config import Settings

ROOT = Path(__file__).resolve().parents[1]


class StartupError(Exception):
    pass


def configure() -> tuple[Settings, dict[str, str]]:
    env_file = ROOT / ".env"
    if not env_file.exists():
        content = (ROOT / ".env.example").read_text()
        content = content.replace(
            "OPERATOR_API_TOKEN=\n", f"OPERATOR_API_TOKEN={secrets.token_urlsafe(32)}\n", 1
        )
        with open(
            env_file, "x", encoding="utf-8", opener=lambda path, flags: os.open(path, flags, 0o600)
        ) as stream:
            stream.write(content)
        print("Created .env with a private operator token (mock mode).", flush=True)
    values = dotenv_values(env_file)
    if not os.environ.get("OPERATOR_API_TOKEN") and not values.get("OPERATOR_API_TOKEN"):
        if "OPERATOR_API_TOKEN" in os.environ:
            raise StartupError("Unset the empty OPERATOR_API_TOKEN environment override")
        lines = env_file.read_text().splitlines()
        lines = [line for line in lines if not line.startswith("OPERATOR_API_TOKEN=")]
        env_file.write_text(
            "\n".join(lines) + f"\nOPERATOR_API_TOKEN={secrets.token_urlsafe(32)}\n"
        )
        env_file.chmod(0o600)
        values = dotenv_values(env_file)
        print("Saved a generated operator token in .env.", flush=True)
    settings = Settings()
    runtime = make_url(settings.database_url.get_secret_value())
    config = {**{key: value for key, value in values.items() if value is not None}, **os.environ}
    port = int(config.get("POSTGRES_PORT", "5432"))
    database = config.get("POSTGRES_DB", "decisionflow")
    if (
        runtime.host not in ("localhost", "127.0.0.1", "::1")
        or (runtime.port or 5432) != port
        or runtime.database != database
    ):
        raise StartupError(
            "Local launcher requires DATABASE_URL to match the local Compose database and port"
        )
    password = settings.database_runtime_password
    if (
        runtime.username != "decisionflow_app"
        or password is None
        or runtime.password != password.get_secret_value()
    ):
        raise StartupError(
            "Runtime DATABASE_URL must match decisionflow_app and DATABASE_RUNTIME_PASSWORD"
        )
    admin = config.get("MIGRATION_DATABASE_URL") or URL.create(
        "postgresql",
        username=config.get("POSTGRES_USER", "decisionflow"),
        password=config.get("POSTGRES_PASSWORD", "decisionflow-local-only"),
        host=runtime.host,
        port=port,
        database=database,
    ).render_as_string(hide_password=False)
    return settings, {**os.environ, "DATABASE_URL": admin}


async def command(*args: str, env: dict[str, str] | None = None) -> None:
    process = await asyncio.create_subprocess_exec(*args, cwd=ROOT, env=env, start_new_session=True)
    try:
        code = await process.wait()
    except asyncio.CancelledError:
        await stop(process)
        raise
    if code:
        raise StartupError("Initialization command failed")


async def stop(process: asyncio.subprocess.Process) -> None:
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    try:
        await asyncio.wait_for(process.wait(), 15)
    except TimeoutError:
        with suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)
        await process.wait()


async def serve(port: int, ui_port: int = 8501) -> None:
    import sys

    stopped = asyncio.Event()
    loop = asyncio.get_running_loop()
    for signum in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(signum, stopped.set)
    children: list[asyncio.subprocess.Process] = []
    tasks: list[asyncio.Task[int]] = []
    try:
        for args in (
            [
                sys.executable,
                "-m",
                "uvicorn",
                "decisionflow.api.app:create_app",
                "--factory",
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
                "--no-access-log",
            ],
            [sys.executable, "-m", "decisionflow.worker"],
            [
                sys.executable,
                "-m",
                "streamlit",
                "run",
                str(ROOT / "src/decisionflow/ui/app.py"),
                "--server.address",
                "127.0.0.1",
                "--server.port",
                str(ui_port),
                "--server.headless",
                "true",
                "--browser.gatherUsageStats",
                "false",
            ],
        ):
            children.append(
                await asyncio.create_subprocess_exec(
                    *args,
                    cwd=ROOT,
                    start_new_session=True,
                    env={**os.environ, "DECISIONFLOW_API_URL": f"http://127.0.0.1:{port}"},
                )
            )
        print(
            f"Open UI: http://127.0.0.1:{ui_port} | API: http://127.0.0.1:{port} "
            "| Ctrl+C stops all.",
            flush=True,
        )
        print(
            "Database is retained. Token is in .env; API docs require bearer authentication.",
            flush=True,
        )
        tasks = [asyncio.create_task(child.wait()) for child in children]
        signal_task = asyncio.create_task(stopped.wait())
        done, _ = await asyncio.wait([*tasks, signal_task], return_when=asyncio.FIRST_COMPLETED)
        signal_task.cancel()
        await asyncio.gather(signal_task, return_exceptions=True)
        if not stopped.is_set():
            raise StartupError("An application process exited; stopped API, worker and UI")
    finally:
        await asyncio.gather(*(stop(child) for child in children))
        await asyncio.gather(*tasks, return_exceptions=True)


async def start(port: int, ui_port: int = 8501) -> None:
    import sys

    if shutil.which("docker") is None:
        raise StartupError("Docker with Compose is required")
    settings, admin_env = configure()
    print("Starting local database and applying initialization...", flush=True)
    await command(
        "docker",
        "compose",
        "-f",
        "compose.yaml",
        "-f",
        "compose.local.yaml",
        "up",
        "-d",
        "--wait",
        "db",
    )
    await command(sys.executable, "-m", "alembic", "upgrade", "head", env=admin_env)
    for operation in ("init-checkpoints", "init-runtime-role"):
        await command(sys.executable, "-m", "decisionflow.cli", operation, env=admin_env)
    settings.upload_directory.mkdir(parents=True, exist_ok=True)
    await serve(port, ui_port)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8000, choices=range(1, 65536), metavar="PORT")
    parser.add_argument(
        "--ui-port", type=int, default=8501, choices=range(1, 65536), metavar="PORT"
    )
    args = parser.parse_args()
    if args.port == args.ui_port:
        parser.error("API and UI ports must differ")
    try:
        asyncio.run(start(args.port, args.ui_port))
    except KeyboardInterrupt:
        pass
    except StartupError as exc:
        parser.exit(1, f"Startup failed: {exc}\n")
    except Exception:
        parser.exit(
            1, "Startup failed; check Docker, local configuration and database credentials.\n"
        )


if __name__ == "__main__":
    main()
