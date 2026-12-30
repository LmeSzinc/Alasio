"""
Command line entry of the release cleanup.
"""
import argparse

from alasio.deploy_dev.cleanup.release import cleanup


def main(argv=None):
    """
    Command line entry of the release cleanup

    Args:
        argv (list[str]): Command line arguments. Defaults to None,
            sys.argv[1:]
    """
    parser = argparse.ArgumentParser(
        description='Cleanup a release folder before packing it into an archive',
    )
    parser.add_argument(
        '--root',
        required=True,
        help='path to the release folder',
    )
    args = parser.parse_args(argv)
    cleanup(args.root)


if __name__ == '__main__':
    main()
