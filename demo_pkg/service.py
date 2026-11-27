from demo_pkg.util import helper


class Service:
    def handle(self, value):
        return self.validate(value)

    def validate(self, value):
        return helper(value)


_service = Service()


def handle(value):
    return _service.handle(value)
