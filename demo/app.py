import threading

from service import handle, worker
from util import helper


def main():
    handle("ok")
    for i in range(3):
        helper(i)
    try:
        handle("bad")
    except ValueError:
        pass
    thread = threading.Thread(target=worker)
    thread.start()
    thread.join()


if __name__ == "__main__":
    main()
