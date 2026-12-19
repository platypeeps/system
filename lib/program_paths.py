"""The program paths a LaunchAgent or a cron job names that are gone (sd:14872).

    program_paths.py plist FILE   the programs FILE's ProgramArguments runs
    program_paths.py command      the programs the shell command on stdin runs

Prints each absolute program path that does not exist, one per line, and
exits 1 when it printed one, 0 when none, 2 when FILE is no readable plist.

A pack delete (sd:13764) left a LaunchAgent exiting 127,
unseen for 80 minutes. A program is the first word of each simple command,
or the script an interpreter (sh, bash, python3) runs, or `$0` after a
shell's `-c` script. Only absolute paths with no `$` are checked: anything
else needs the shell's lookup, which a check cannot repeat. A command that
does not parse names nothing.
"""

import os
import plistlib
import re
import shlex
import sys

#: Words that run the word after them.
PREFIXES = {"exec", "env", "nohup", "command", "job-launch", "{", "}", "!", "if", "then",
            "else", "elif", "do", "while", "until", "fi", "done"}
#: Programs whose first non-option argument is the script they run.
INTERPRETERS = {"sh", "bash", "zsh", "dash", "python", "python3", "perl", "ruby", "node", ".",
                "source"}
#: Bounds that run the words after their duration (lib/bounded.sh).
BOUNDS = {"st_step", "st_bounded", "timeout"}
#: timeout's options whose value is the next word (sd:14948).
TIMEOUT_VALUED = {"-k", "-s", "--kill-after", "--signal"}
SEPARATORS = {"&&", "||", ";", ";;", "|", "&", "(", ")"}
ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=")


def programs(words):
    """The program words of one simple command."""
    i, found = 0, []
    while i < len(words):
        name = os.path.basename(words[i])
        if name in BOUNDS:
            i += 1
            while name == "timeout" and i < len(words) and words[i].startswith("-"):
                word = words[i]
                i += 2 if word in TIMEOUT_VALUED else 1
                if word == "--":
                    break
            i += 1  # the duration
        elif name in PREFIXES:
            # A launcher is a program too: job-launch heads each cron plist.
            found.append(words[i])
            i += 1
        elif ASSIGNMENT.match(words[i]):
            i += 1
        else:
            break
    if i >= len(words):
        return found
    found.append(words[i])
    if os.path.basename(words[i]) in INTERPRETERS:
        j = i + 1
        while j < len(words) and words[j].startswith("-"):
            if words[j] == "-c":
                # -c SCRIPT [$0 ...]: the shell runs SCRIPT with $0 set.
                return found + words[j + 2:j + 3]
            j += 1
        found += words[j:j + 1]
    return found


def command_programs(text):
    try:
        lexer = shlex.shlex(text, posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        tokens = list(lexer)
    except ValueError:
        return []
    found, words = [], []
    for token in tokens + [";"]:
        if token in SEPARATORS:
            found += programs(words)
            words = []
        else:
            words.append(token)
    return found


def plist_programs(path):
    with open(path, "rb") as f:
        data = plistlib.load(f)
    args = data.get("ProgramArguments") or []
    if not isinstance(args, list) or not all(isinstance(a, str) for a in args):
        raise ValueError("ProgramArguments is not a list of strings")
    program = data.get("Program")
    # With Program set, ProgramArguments[0] is argv[0] alone.
    return programs([program] + args[1:]) if isinstance(program, str) else programs(args)


def missing(paths):
    return [p for p in dict.fromkeys(paths) if p.startswith("/") and "$" not in p and not os.path.exists(p)]


def main(argv):
    if argv[1:2] == ["command"] and len(argv) == 2:
        found = command_programs(sys.stdin.read())
    elif argv[1:2] == ["plist"] and len(argv) == 3:
        try:
            found = plist_programs(argv[2])
        except (OSError, ValueError, plistlib.InvalidFileException) as exc:
            print(f"program_paths.py: {argv[2]}: {exc}", file=sys.stderr)
            return 2
    else:
        print("usage: program_paths.py plist FILE | command < TEXT", file=sys.stderr)
        return 2
    gone = missing(found)
    for path in gone:
        print(path)
    return 1 if gone else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
