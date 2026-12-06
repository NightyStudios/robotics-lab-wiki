"""Russian prompts for the pinned LeRobot motor commands."""

import builtins
from contextlib import redirect_stderr
from importlib import import_module
import io
import logging
import os
from pathlib import Path
import re
import sys
import tempfile
import termios
import traceback


LOG_DIR = Path('/workspace/data/logs')
SETUP_PROMPT = re.compile(r"Connect the controller board to the '([^']+)' motor only and press enter\.")
MOTOR_SET = re.compile(r"'([^']+)' motor id set to (\d+)")
SAVED_PROMPT = re.compile(
    r"Press ENTER to use provided calibration file associated with the id (.+), "
    r"or type 'c' and press ENTER to run calibration: "
)


TABLE_RULE = '-' * 43


class CalibrationTable:
    def __init__(self, output):
        self.output = output
        self.live = output.isatty() and os.environ.get('TERM') != 'dumb'
        self.rows = []
        self.height = 0
        self.terminal_modes = None

    def capture(self, message):
        if message == '\n' + TABLE_RULE:
            self.rows = [TABLE_RULE]
            if self.live and sys.stdin.isatty() and self.terminal_modes is None:
                try:
                    modes = termios.tcgetattr(sys.stdin)
                    quiet = modes.copy()
                    # Enter must not insert a line into the live table.
                    quiet[3] &= ~(termios.ECHO | termios.ECHONL)
                    termios.tcsetattr(sys.stdin, termios.TCSANOW, quiet)
                    self.terminal_modes = modes
                except termios.error:
                    pass
            return True
        if self.rows and message.count('|') == 3:
            self.rows.append(message)
            return True
        return False

    def refresh(self, final=False):
        if not self.rows or (not self.live and not final):
            return
        rows = [*self.rows, TABLE_RULE]
        if self.height:
            self.output.write(f'\033[{self.height}F')
        self.output.write('\n'.join(rows) + '\n')
        self.output.flush()
        self.height = len(rows)
        self.rows.clear()

    def finish(self):
        self.refresh(final=True)
        self.height = 0
        if self.terminal_modes is not None:
            termios.tcsetattr(sys.stdin, termios.TCSANOW, self.terminal_modes)
            self.terminal_modes = None


def translate_prompt(prompt):
    if match := SETUP_PROMPT.fullmatch(prompt):
        return f'Подключите к плате только мотор «{match[1]}» и нажмите Enter. '
    if prompt == 'Move the joints to the middle of their range of motion and press ENTER....':
        return '1. Вручную установите суставы в среднее положение и нажмите Enter. '
    return prompt


def translate_output(message):
    if match := MOTOR_SET.fullmatch(message):
        return f'Мотор «{match[1]}» получил ID {match[2]}.', 32
    if message == 'Calibration saved to':
        return 'Калибровка сохранена в', 32
    if message.startswith('Move [') and 'Recording positions. Press ENTER to stop...' in message:
        return ('Запущена калибровка диапазонов движения манипулятора. '
                'Вручную пройдите полный диапазон каждого сустава. Нажмите Enter для завершения.'), 36
    if message.startswith('Video walkthrough: ') or ('C-clamp' in message and 'table edge' in message):
        return None, None
    if '|' in message:
        columns = [column.strip() for column in message.split('|')]
        if columns == ['NAME', 'MIN', 'POS', 'MAX']:
            return f"{'СУСТАВ':<15} | {'МИН':>6} | {'ПОЗ':>6} | {'МАКС':>6}", None
    return message, None


def motor_error(error, command, role):
    message = str(error)
    if 'motor check failed on port' in message:
        if message.rpartition('Full found motor list (id: model_number):')[2].strip() == '{}':
            return f'Ни один мотор руки {role} не ответил.'
        missing = re.findall(r'^\s*-\s+(\d+) \(expected model:', message, re.MULTILINE)
        wrong = re.findall(r'^\s*-\s+(\d+) \([^)]+\): expected \d+, found \d+', message, re.MULTILINE)
        details = [f'Не удалось проверить моторы руки {role}.']
        if missing:
            details.append(f'Не ответили моторы с ID {", ".join(missing)}.')
        if wrong:
            details.append(f'Модель мотора не совпадает с ожидаемой для ID {", ".join(wrong)}.')
        return ' '.join(details)
    if match := re.fullmatch(r"Motor '([^']+)' \(model '[^']+'\) was not found\. Make sure it is connected\.", message):
        return f'Мотор «{match[1]}» не ответил.'
    if match := re.match(r"'([^']+)' does not answer as motor ID (\d+) ", message):
        return f'Мотор «{match[1]}» не ответил с ID {match[2]} после настройки.'
    if 'only the intended motor' in message:
        return 'Обнаружен мотор другой модели.'
    if message.startswith('Some motors have the same min and max values:'):
        names = re.findall(r"'([^']+)'", message)
        return f'Не записан диапазон для суставов: {", ".join(names)}.'
    if 'Could not connect on port' in message:
        return f'Не удалось открыть порт руки {role}.'
    if isinstance(error, ConnectionError):
        return f'Сбой связи с моторами руки {role}.'
    if isinstance(error, EOFError):
        return 'Не удалось прочитать ввод.'
    operation = 'калибровку' if command == 'calibrate' else 'настройку моторов'
    return f'Не удалось завершить {operation} руки {role}.'


def print_help(command):
    action = 'Калибровка руки' if command == 'calibrate' else 'Настройка ID и скорости связи моторов'
    print(action)
    print(f'  so101 {command} leader|follower [параметры LeRobot]')
    print('  --config_path ПУТЬ — собственный профиль')
    print('  --teleop.port ПОРТ / --robot.port ПОРТ — порт ведущей / ведомой руки')
    print('  --teleop.id ID / --robot.id ID — идентификатор руки')
    if command == 'calibrate':
        print('  --teleop.calibration_dir ПАПКА / --robot.calibration_dir ПАПКА — каталог калибровки')
    else:
        print('Подключайте по одному мотору по подсказкам.')
    print(f'Полный список параметров LeRobot доступен через lerobot-{command} --help.')


def run(command, role, arguments, status):
    executable = 'lerobot-' + command
    module = 'lerobot.scripts.' + executable.replace('-', '_')
    diagnostics = io.StringIO()
    original_input, original_print, original_argv = builtins.input, builtins.print, sys.argv
    stderr = sys.stderr
    root_logger = logging.getLogger()
    handlers, level = root_logger.handlers[:], root_logger.level
    use_saved_calibration = False
    table = CalibrationTable(sys.stdout) if command == 'calibrate' else None
    motors_bus = None

    def localized_input(prompt=''):
        nonlocal use_saved_calibration
        if match := SAVED_PROMPT.fullmatch(prompt):
            status(f'Сохранённая калибровка «{match[1]}» найдена.', 33, file=sys.stdout)
            original_print('1 — Применить сохранённую калибровку')
            original_print('2 — Выполнить новую калибровку и перезаписать сохранённую')
            while True:
                choice = original_input('Введите 1 или 2: ').strip()
                if choice in ('1', '2'):
                    use_saved_calibration = choice == '1'
                    return '' if use_saved_calibration else 'c'
                status('Ошибка: Недопустимый выбор.', 33, file=stderr)
        return original_input(translate_prompt(prompt))

    def localized_print(*values, **kwargs):
        if not values or not isinstance(values[0], str):
            return original_print(*values, **kwargs)
        text, color = translate_output(values[0])
        if text is None:
            return
        if table:
            if table.capture(text):
                return
            table.finish()
        if color is not None and not kwargs:
            status(' '.join((text, *map(str, values[1:]))), color, file=sys.stdout)
        else:
            original_print(text, *values[1:], **kwargs)

    try:
        sys.argv = [executable, *arguments]
        builtins.input, builtins.print = localized_input, localized_print
        if table:
            from lerobot.motors import motors_bus

            move_cursor_up = motors_bus.move_cursor_up
            motors_bus.move_cursor_up = lambda lines: table.refresh()
            status(f'Калибровка руки {role}', 36, file=sys.stdout)
        with redirect_stderr(diagnostics):
            import_module(module).main()
    except KeyboardInterrupt:
        status('Операция прервана.', 33, file=stderr)
        return 130
    except SystemExit as error:
        if not error.code:
            return 0
        traceback.print_exc(file=diagnostics)
        failure = 'Не удалось обработать параметры команды.'
        code = error.code if isinstance(error.code, int) else 1
    except Exception as error:
        traceback.print_exc(file=diagnostics)
        failure = motor_error(error, command, role)
        code = 1
    else:
        if command == 'setup-motors':
            status(f'Моторы руки {role} успешно настроены.', 32, file=sys.stdout)
        elif use_saved_calibration:
            status('Сохранённая калибровка применена.', 32, file=sys.stdout)
        return 0
    finally:
        builtins.input, builtins.print, sys.argv = original_input, original_print, original_argv
        if motors_bus is not None:
            motors_bus.move_cursor_up = move_cursor_up
            table.finish()
        for handler in root_logger.handlers:
            if handler not in handlers:
                handler.close()
        root_logger.handlers[:] = handlers
        root_logger.setLevel(level)

    status(f'Ошибка: {failure}', 33, file=stderr)
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=LOG_DIR,
                                         prefix=f'{command}-{role}-', suffix='.log', delete=False) as log:
            log.write(diagnostics.getvalue())
        status(f'Журнал диагностики: {log.name}', 33, file=stderr)
    except OSError:
        status('Не удалось сохранить журнал диагностики.', 33, file=stderr)
    return code
