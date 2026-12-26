"""Measure the Playwright fixture's renderer processes on hosts without /proc."""

import sys

import psutil

if __name__ == "__main__":
    total = 0
    for pid in map(int, sys.argv[1:]):
        try:
            total += psutil.Process(pid).memory_info().rss
        except psutil.NoSuchProcess:
            continue
    print(total)
