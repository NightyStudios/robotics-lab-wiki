"""Concise terminal output around the original LeRobot teleoperation loop."""

from collections import Counter
from contextlib import redirect_stderr, redirect_stdout
import logging
import re
import sys
import tempfile
import time
import traceback
from unittest.mock import patch

from so101_motors import LOG_DIR, motor_error


class TeleoperationConsole(logging.Handler):
    def __init__(self, status, output, errors):
        super().__init__(logging.INFO)
        self.status = status
        self.output = output
        self.errors = errors
        self.warning_counts = Counter()
        self.last_report = time.monotonic()
        self.run_summary = None
        self.reported_error = None

    def emit(self, record):
        message = record.getMessage()
        if message.startswith('Cadence summary — whole run'):
            self.run_summary = message
        elif record.levelno >= logging.WARNING:
            if record.levelno >= logging.ERROR:
                self.status(f'Ошибка LeRobot ({record.name}).', 33, file=self.errors)
                return
            if message.startswith('Control loop is running slower'):
                category = 'превышение времени шага'
            elif message.startswith('Relative goal position magnitude had to be clamped'):
                category = 'ограничение положения'
            else:
                self.status(f'Предупреждение LeRobot ({record.name}).', 33, file=self.errors)
                return
            self.warning_counts[category] += 1
            if time.monotonic() - self.last_report >= 5:
                self.flush_warnings()

    def flush_warnings(self):
        if self.warning_counts:
            counts = ', '.join(f'{category} — {count}' for category, count in self.warning_counts.items())
            self.status(f'Предупреждения: {counts}.', 33, file=self.errors)
            self.warning_counts.clear()
            self.last_report = time.monotonic()

    def print_summary(self):
        if not self.run_summary:
            return
        cadence = re.search(r'effective cadence: ([\d.]+) Hz over ([\d.]+) s', self.run_summary)
        target = re.search(r'target ([\d.]+) Hz', self.run_summary)
        if cadence and target:
            actual = cadence[1].replace('.', ',')
            duration = cadence[2].replace('.', ',')
            self.status(f'Средняя частота {actual} из {target[1]} Гц за {duration} с.', 37, file=self.output)

    def report_error(self, error):
        if error is not self.reported_error:
            self.status(f'Ошибка: {describe_error(error)}', 33, file=self.errors)
            self.reported_error = error


def describe_error(error):
    message = str(error)
    role = None
    for frame in traceback.extract_tb(error.__traceback__):
        if '/so_follower/' in frame.filename:
            role = 'follower'
        elif '/so_leader/' in frame.filename:
            role = 'leader'
    if not role:
        port = re.search(r'/dev/so101-(leader|follower)\b', message)
        role = port[1] if port else None

    timed_out = 'timed out' in message.lower()
    arm = f' руки {role}' if role else ''
    if 'Failed to disable torque' in message:
        reason = ' (таймаут связи)' if timed_out else ''
        return f'Не удалось отключить момент моторов{arm}{reason}.'
    if timed_out:
        motor = re.search(r'\bmotor (?:ID )?(\d+):', message, re.IGNORECASE)
        detail = f', ID мотора {motor[1]}' if motor else ''
        action = 'чтения положения моторов' if 'Present_Position' in message else 'связи с моторами'
        return f'Таймаут {action}{arm}{detail}.'
    if role and ('motor check failed on port' in message or 'Could not connect on port' in message):
        return motor_error(error, 'teleoperate', role)
    if isinstance(error, ConnectionError):
        return f'Сбой связи с моторами{arm}.'
    if isinstance(error, FileNotFoundError) and error.filename:
        return f'Файл не найден: {error.filename}.'
    return f'Сбой телеоперации ({type(error).__name__}).'


def run(arguments, status, *, preview_roles=()):
    output, errors = sys.stdout, sys.stderr
    console = TeleoperationConsole(status, output, errors)
    log_options = dict(mode='w', encoding='utf-8', prefix='teleoperate-', suffix='.log', delete=False)
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        log = tempfile.NamedTemporaryFile(dir=LOG_DIR, **log_options)
    except OSError:
        status('Не удалось открыть журнал в рабочей папке.', 33, file=errors)
        log = tempfile.NamedTemporaryFile(**log_options)

    status('Подключение к манипуляторам...', 36, file=output)
    status(f'Журнал: {log.name}', 37, file=output)
    original_argv = sys.argv
    root_logger = logging.getLogger()
    handlers, level = root_logger.handlers[:], root_logger.level
    code = 0
    with log, redirect_stdout(log), redirect_stderr(log):
        try:
            sys.argv = ['lerobot-teleoperate', *arguments]
            from lerobot.scripts import lerobot_teleoperate as upstream

            init_logging = upstream.init_logging
            teleop_loop = upstream.teleop_loop
            move_cursor_up = upstream.move_cursor_up
            original_print = vars(upstream).get('print')

            def init_with_console():
                init_logging()
                root_logger.addHandler(console)

            def report_loop(**kwargs):
                status(f'Телеоперация запущена · {kwargs["fps"]:g} Гц.', 32, file=output)
                try:
                    return teleop_loop(**kwargs)
                except Exception as error:
                    console.report_error(error)
                    raise

            def display(*values, **kwargs):
                if preview_roles:
                    return
                print(*values, **kwargs)
                # Explicit --display_data still shows its live joint table.
                if values and 'file' not in kwargs and not str(values[0]).startswith('Teleop loop time:'):
                    print(*values, file=output, **kwargs)

            def move_cursor(lines):
                if preview_roles:
                    return
                move_cursor_up(lines)
                if lines > 1 and output.isatty():
                    print(f'\033[{lines}A', end='', file=output)

            upstream.init_logging = init_with_console
            upstream.teleop_loop = report_loop
            upstream.print = display
            upstream.move_cursor_up = move_cursor
            try:
                if preview_roles:
                    from so101_dataset import live_preview

                    start, show, finish = live_preview(preview_roles)
                    try:
                        with patch.multiple(
                            upstream, init_visualization=start, log_visualization_data=show,
                            shutdown_visualization=finish,
                        ):
                            upstream.main()
                    finally:
                        finish()
                else:
                    upstream.main()
            finally:
                upstream.init_logging = init_logging
                upstream.teleop_loop = teleop_loop
                upstream.move_cursor_up = move_cursor_up
                if original_print is None:
                    del upstream.print
                else:
                    upstream.print = original_print
        except KeyboardInterrupt:
            code = 130
        except SystemExit as error:
            if error.code:
                traceback.print_exc(file=log)
                status('Ошибка: Не удалось обработать параметры команды.', 33, file=errors)
                code = error.code if isinstance(error.code, int) else 1
        except Exception as error:
            traceback.print_exc(file=log)
            console.report_error(error)
            code = 1
        finally:
            sys.argv = original_argv
            for handler in root_logger.handlers:
                if handler not in handlers:
                    handler.close()
            root_logger.handlers[:] = handlers
            root_logger.setLevel(level)
            console.close()

    console.flush_warnings()
    console.print_summary()
    if code == 0:
        status('Телеоперация завершена.', 32, file=output)
    elif code == 130:
        status('Телеоперация прервана.', 33, file=errors)
    return code
