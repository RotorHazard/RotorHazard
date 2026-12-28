'''Runs the unit tests in several processes at once.

python run_tests.py                 (all tests)
python run_tests.py test_server     (one file; a class or test may also be given, as test_server.ServerTest.test_name)
python run_tests.py --help          (options)
'''
import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest

TESTS_DIR = os.path.dirname(os.path.realpath(__file__))

DEFAULT_MAX_JOBS = 8
TEST_TIME_LIMIT_SECS = 120  # a test that takes longer is stopped, and fails
LOG_LINES_SHOWN = 30  # end of the output of a process that ended during a test

# approximate time per test, used to share out the processes
MODULE_TEST_SECS = {'test_scanner': 3.0, 'test_socket_ports': 3.5, 'test_server': 1.0}
DEFAULT_TEST_SECS = 0.1


#
# Child processes
#

def open_results():
    '''Returns a stream to the parent process; other output goes to stderr (the log file)'''
    results = os.fdopen(os.dup(1), 'w', encoding='utf-8')
    os.dup2(2, 1)
    return results


def send(results, data):
    results.write(json.dumps(data) + '\n')
    results.flush()


def list_tests():
    '''Sends the names of all tests, and any errors loading them'''
    results = open_results()
    loader = unittest.TestLoader()
    names = []
    def add_names(suite):
        for item in suite:
            if isinstance(item, unittest.TestSuite):
                add_names(item)
            elif not type(item).__module__.startswith('unittest.'):  # (not a file that failed to load)
                names.append(item.id())
    add_names(loader.discover(TESTS_DIR))
    send(results, {'tests': names, 'errors': loader.errors})


def run_worker():
    '''Runs the tests named on stdin, sending the result of each'''
    results = open_results()
    for line in sys.stdin:
        start = time.monotonic()
        result = unittest.TestResult()
        unittest.defaultTestLoader.loadTestsFromName(line.strip()).run(result)
        errors = [text for _, text in result.failures + result.errors]
        errors += ['Unexpected success'] * len(result.unexpectedSuccesses)
        send(results, {'errors': errors, 'skipped': bool(result.skipped), 'secs': time.monotonic() - start})


def end_process():
    '''Ends without waiting for threads left by the tests'''
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(0)


#
# Parent process
#

class Worker:
    '''Child process, with its own data folder and log file'''

    def __init__(self, temp_dir, arg):
        self.work_dir = tempfile.mkdtemp(dir=temp_dir)
        self.log_path = os.path.join(self.work_dir, 'output.log')
        env = dict(os.environ, RH_DATA_DIR=self.work_dir, TEMP=self.work_dir, TMP=self.work_dir, TMPDIR=self.work_dir,
                   PYTHONIOENCODING='utf-8')
        with open(self.log_path, 'wb') as log_file:
            # (a new process group, so that Ctrl-C is handled only by the parent process)
            self.process = subprocess.Popen([sys.executable, os.path.realpath(__file__), arg], cwd=TESTS_DIR, env=env,
                                            creationflags=getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0), start_new_session=True,
                                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log_file, encoding='utf-8')

    def read_result(self):
        '''Returns the next result, or None if the process ended or took too long (and was stopped)'''
        timer = threading.Timer(TEST_TIME_LIMIT_SECS, self.process.kill)
        timer.start()
        try:
            line = self.process.stdout.readline()
        finally:
            timer.cancel()
        return json.loads(line) if line.endswith('\n') else None

    def run_test(self, name):
        start = time.monotonic()
        try:
            self.process.stdin.write(name + '\n')
            self.process.stdin.flush()
            result = self.read_result()
        except OSError:
            result = None
        if result is None:
            secs = time.monotonic() - start
            reason = 'Stopped after {} seconds'.format(TEST_TIME_LIMIT_SECS) if secs >= TEST_TIME_LIMIT_SECS else 'The test process ended'
            result = {'errors': ['{}; end of its output:\n{}'.format(reason, self.log_end())], 'skipped': False, 'secs': secs, 'ended': True}
        return result

    def log_end(self):
        with open(self.log_path, encoding='utf-8', errors='replace') as log_file:
            return ''.join(log_file.readlines()[-LOG_LINES_SHOWN:])

    def close(self):
        try:
            self.process.stdin.close()
        except OSError:
            pass
        try:
            self.process.wait(10)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()
        self.process.stdout.close()


class TestRun:
    '''Runs tests in a number of processes; each process has the tests of one file at a time'''

    def __init__(self, names, jobs, temp_dir, verbose=False):
        self.temp_dir = temp_dir
        self.verbose = verbose
        self.lock = threading.Lock()
        self.pending = {}  # module name -> names of the tests not started yet
        for name in names:
            self.pending.setdefault(name.split('.')[0], []).append(name)
        self.unfinished = {module: len(tests) for module, tests in self.pending.items()}
        self.active = dict.fromkeys(self.pending, 0)  # module name -> number of processes running its tests
        self.workers = set()
        self.results = {}  # test name -> result
        self.error = None
        self.stopped_flag = False
        self.threads = [threading.Thread(target=self.run_thread, daemon=True) for _ in range(min(jobs, len(names)))]

    def run(self):
        for thread in self.threads:
            thread.start()
        try:
            for thread in self.threads:
                while thread.is_alive():
                    thread.join(0.2)  # (so that Ctrl-C is noticed)
        except KeyboardInterrupt:
            with self.lock:
                self.stopped_flag = True
                for worker in self.workers:
                    worker.process.kill()
            for thread in self.threads:
                thread.join(10)
            raise
        if self.error:
            raise self.error
        return self.results

    def next_module(self):
        '''Returns the file with the most work left for each process, or None if all tests were started'''
        with self.lock:
            modules = [module for module, tests in self.pending.items() if tests]
            if not modules or self.stopped_flag:
                return None
            module = max(modules, key=lambda item: len(self.pending[item]) * MODULE_TEST_SECS.get(item, DEFAULT_TEST_SECS) / \
                                                   (self.active[item] + 1))
            self.active[module] += 1
            return module

    def next_test(self, module):
        with self.lock:
            return self.pending[module].pop(0) if self.pending[module] and not self.stopped_flag else None

    def run_thread(self):
        try:
            while True:
                module = self.next_module()
                if not module:
                    return
                try:
                    self.run_module(module)
                finally:
                    with self.lock:
                        self.active[module] -= 1
        except Exception as ex:
            self.error = ex
            self.stopped_flag = True

    def run_module(self, module):
        worker = None
        try:
            while True:
                name = self.next_test(module)
                if not name:
                    return
                if not worker:
                    worker = Worker(self.temp_dir, '--worker')
                    with self.lock:
                        self.workers.add(worker)
                result = worker.run_test(name)
                if self.stopped_flag:
                    return
                self.add_result(module, name, result)
                if result.get('ended'):
                    self.close_worker(worker)
                    worker = None
        finally:
            if worker:
                self.close_worker(worker)

    def close_worker(self, worker):
        with self.lock:
            self.workers.discard(worker)
        worker.close()

    def add_result(self, module, name, result):
        with self.lock:
            self.results[name] = result
            if result['errors'] or self.verbose:
                print('{:6.1f}s  {}  {}'.format(result['secs'], 'FAILED ' if result['errors'] else 'skipped' if result['skipped'] else 'ok     ', name), flush=True)
            self.unfinished[module] -= 1
            if not self.unfinished[module]:
                items = [item for item_name, item in self.results.items() if item_name.split('.')[0] == module]
                failed = sum(1 for item in items if item['errors'])
                print('{}: {}, {}'.format(module, count_str(len(items), 'test'), '{} failed'.format(failed) if failed else 'ok'), flush=True)


def get_tests(temp_dir, selected):
    '''Returns the names of the tests to run, and any errors loading them'''
    worker = Worker(temp_dir, '--list')
    try:
        found = worker.read_result()
        if found is None:
            raise RuntimeError('Unable to load the tests:\n' + worker.log_end())
    finally:
        worker.close()
    names = found['tests']
    if selected:
        for item in selected:
            if not any(name == item or name.startswith(item + '.') for name in names):
                raise RuntimeError('\n'.join(["No tests found for '{}'".format(item)] + found['errors']))
        names = [name for name in names if any(name == item or name.startswith(item + '.') for item in selected)]
    return names, found['errors'] if not selected else []


def count_str(count, text):
    return '{} {}{}'.format(count, text, '' if count == 1 else 's')


def show_errors(name, errors):
    print('\n{}\n{}\n{}\n{}'.format('=' * 70, name, '-' * 70, '\n'.join(errors).rstrip()))


def run_tests(args, temp_dir):
    '''Returns True if all tests passed'''
    start = time.monotonic()
    names, load_errors = get_tests(temp_dir, args.tests)
    print('Running {} (processes: {})'.format(count_str(len(names), 'test'), args.jobs), flush=True)
    results = TestRun(names, args.jobs, temp_dir, args.verbose).run() if names else {}
    failed = {name: result for name, result in results.items() if result['errors']}

    # the failed tests are run again with nothing else running, as a busy computer can make a test fail
    retry_passed = []
    if failed and not args.no_retry:
        print('\nRunning {} again'.format(count_str(len(failed), 'failed test')), flush=True)
        retried = TestRun(sorted(failed), 1, temp_dir, True).run()
        retry_passed = [name for name, result in retried.items() if not result['errors']]

    for name in sorted(failed):
        show_errors(name + (' (passed when run again)' if name in retry_passed else ''), failed[name]['errors'])
    for error in load_errors:
        show_errors('Error loading tests', [error])

    num_failed = len(failed) - len(retry_passed)
    skipped = sum(1 for result in results.values() if result['skipped'])
    parts = ['{} passed'.format(len(results) - num_failed - skipped)]
    parts += ['{} {}'.format(count, text) for count, text in ((len(retry_passed), 'of those only when run again'), (num_failed, 'failed'),
                                                              (skipped, 'skipped'), (len(load_errors), 'not loaded')) if count]
    ok_flag = bool(results) and not num_failed and not load_errors
    print('\n{}: {} ({:.0f} seconds)'.format('OK' if ok_flag else 'FAILED', ', '.join(parts), time.monotonic() - start), flush=True)
    return ok_flag


def remove_dir(path):
    '''Removes a folder; tries again for a while, as files of a process that was stopped may still be in use'''
    for _ in range(10):
        shutil.rmtree(path, ignore_errors=True)
        if not os.path.exists(path):
            break
        time.sleep(0.2)


def main():
    parser = argparse.ArgumentParser(description='Runs the unit tests in several processes at once.')
    parser.add_argument('tests', nargs='*', help='files, classes or tests to run, as test_server or test_server.ServerTest.test_name (default: all)')
    parser.add_argument('-j', '--jobs', type=int, default=min(os.cpu_count() or 1, DEFAULT_MAX_JOBS), help='number of processes (default: %(default)s)')
    parser.add_argument('-v', '--verbose', action='store_true', help='show each test and its time')
    parser.add_argument('--no-retry', action='store_true', help="don't run failed tests again")
    args = parser.parse_args()
    if args.jobs < 1:
        parser.error('the number of processes must be at least 1')
    args.tests = [item[:-3] if item.endswith('.py') else item for item in args.tests]
    sys.stdout.reconfigure(errors='replace')
    temp_dir = tempfile.mkdtemp(prefix='rh_tests_')
    try:
        return 0 if run_tests(args, temp_dir) else 1
    except RuntimeError as ex:
        print(ex)
        return 1
    except KeyboardInterrupt:
        print('\nStopped')
        return 1
    finally:
        remove_dir(temp_dir)


if __name__ == '__main__':
    if sys.argv[1:] == ['--list']:
        list_tests()
        end_process()
    if sys.argv[1:] == ['--worker']:
        run_worker()
        end_process()
    sys.exit(main())
