import re
import sys


class Pattern:
    def __init__(self, args):
        self.args = args
        self.real = None

    def __getattr__(self, name):
        if name in ("args", "real"):
            raise AttributeError(name)
        if self.real is None:
            self.real = re.compile(*self.args)
        value = getattr(self.real, name)
        setattr(self, name, value)
        return value


def compile(*args):
    return Pattern(args)


class Module:
    def __init__(self, name):
        self.name = name

    def __getattr__(self, attr):
        __import__(self.name)
        return getattr(sys.modules[self.name], attr)
