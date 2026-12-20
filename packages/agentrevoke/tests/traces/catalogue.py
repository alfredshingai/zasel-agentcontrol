"""All known-answer traces, built fresh on each call."""

from traces import ar001, ar002

FACTORIES = [*ar001.ALL, *ar002.ALL]


def all_traces():
    return [f() for f in FACTORIES]
