"""UserPromptSubmit hook for the AMR plugin. Calls the AMR engine installed on this PC.

It always exits 0 and prints nothing when AMR is not installed here (for example in a cloud session),
so it can never block a prompt.
"""
import os
import sys


def main():
    home = os.environ.get("AMR_HOME") or os.path.join(os.environ.get("USERPROFILE") or os.path.expanduser("~"),
                                                       ".claude", "model-router")
    if not os.path.isfile(os.path.join(home, "router.py")):
        return
    sys.path.insert(0, home)
    import router
    raw = sys.stdin.buffer.read().decode("utf-8-sig", errors="replace")
    out = router.hook_main(raw, "plugin")
    if out:
        sys.stdout.write(out)


if __name__ == "__main__":
    try:
        main()
    except BaseException:  # a router problem must never block the user's message
        pass
    sys.exit(0)
