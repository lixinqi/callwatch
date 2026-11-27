from util import helper


class Service:
    def handle(self, value):
        if value == "bad":
            raise ValueError("bad value")
        return self.validate(value)

    def validate(self, value):
        return helper(value)


_service = Service()


def handle(value):
    return _service.handle(value)


def worker():
    return _service.handle("thread")
