import sys


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if args and args[0] == "pre-commit":
        # A commit should only pay for the standalone guard and Git, even
        # when invoked through the installed console script.
        import subprocess
        from . import pre_commit

        try:
            return pre_commit.main(args)
        except (OSError, subprocess.CalledProcessError, ValueError) as exc:
            print(f"geo-seo pre-commit error: {exc}", file=sys.stderr)
            return 2

    from . import cli

    return cli.main(args)


if __name__ == "__main__":
    raise SystemExit(main())
