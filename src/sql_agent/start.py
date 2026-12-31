import signal
import sys
lazy from collections.abc import Callable

lazy from sql_agent import command, page_server


def ask() -> None:
    start(lambda: command.main)


def show_the_page() -> None:
    start(lambda: page_server.main)


def start(load: Callable[[], Callable[[], None]]) -> None:
    on_ctrl_c = signal.getsignal(signal.SIGINT)
    if on_ctrl_c is signal.default_int_handler:
        signal.signal(signal.SIGINT, signal.SIG_DFL)
    main = load()
    signal.signal(signal.SIGINT, on_ctrl_c)
    try:
        main()
    except KeyboardInterrupt:
        sys.exit("Stopped.")
