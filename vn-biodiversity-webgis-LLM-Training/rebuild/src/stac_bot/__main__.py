"""Entry point for explicit offline/read-only rebuild operations."""
import argparse
import json


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('command', choices=['inventory'])
    args = parser.parse_args()
    if args.command == 'inventory':
        from .data import inventory
        print(json.dumps(inventory(), ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
