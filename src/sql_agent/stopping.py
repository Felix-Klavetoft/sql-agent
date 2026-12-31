import asyncio
import signal
import sys
lazy from collections.abc import Coroutine
lazy from types import FrameType
lazy from typing import Any

STOPS = () if sys.platform == "win32" else (signal.SIGTERM, signal.SIGHUP)


def run_until_stopped[T](work: Coroutine[Any, Any, T]) -> T:
    stopped = False

    async def stoppable() -> T:
        task = asyncio.current_task()

        def stop() -> None:
            nonlocal stopped
            if task and not stopped:
                stopped = True
                task.cancel()

        for number in STOPS:
            if signal.getsignal(number) is signal.SIG_DFL:
                asyncio.get_running_loop().add_signal_handler(number, stop)
        return await work

    try:
        return asyncio.run(stoppable())
    except asyncio.CancelledError:
        if stopped:
            raise KeyboardInterrupt from None
        raise


def end_as_sigterm(_number: int, _frame: FrameType | None) -> None:
    signal.raise_signal(signal.SIGTERM)


def let_a_closed_terminal_end_the_program() -> None:
    if sys.platform != "win32" and signal.getsignal(signal.SIGHUP) is signal.SIG_DFL:
        signal.signal(signal.SIGHUP, end_as_sigterm)
