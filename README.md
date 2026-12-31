# askdo

Ask a quick question, or have a small task done, from any shell.

```
$ askdo "how do I see what is using port 3000?"
lsof -i :3000

$ askdo "how much space do my logs take?"
● $ du -sh ~/Library/Logs
  run it? [y]es, [a]ll, [N]o, or say what to do instead: y
  │ 212M	/Users/me/Library/Logs
Your logs take 212 MB.
```

It is one Python file with no dependencies. It works with any OpenAI-compatible endpoint and your own key, and it asks before it runs anything. It is a quick helper, not a full coding agent.

## Install

You need macOS or Linux, with Python 3.8 or newer and bash.

```sh
npm install -g @codecrumb/askdo
```

Or without npm:

```sh
mkdir -p ~/.local/bin
curl -fsSL https://raw.githubusercontent.com/codecrumb/askdo/main/askdo -o ~/.local/bin/askdo
chmod +x ~/.local/bin/askdo
```

(`~/.local/bin` must be on your `PATH`.)

Then choose your endpoint, key and model:

```sh
askdo --setup
```

## Use

```sh
askdo "how do I do X?"           # ask, or give it a task
askdo -c "follow-up"             # continue the last conversation
askdo -y "task"                  # run commands without asking first
askdo -m MODEL "question"        # use another model this once
some-command | askdo "why does this fail?"
askdo --reset                    # forget the last conversation
```

When it wants to run a command, answer:

| Answer | What happens |
|---|---|
| `y` | runs it |
| `a` | runs it, and everything else in this run |
| `n` or Enter | skips it |
| anything else | skips it, and tells the model what you typed, such as `use brew instead` |

## Settings

`--setup` writes `~/.config/askdo/config`. Environment variables with the same names win over the file.

| Setting | Meaning |
|---|---|
| `ASKDO_API_KEY` | your key |
| `ASKDO_BASE_URL` | the endpoint, including `/v1` if it has one. Default: `https://api.deepseek.com` |
| `ASKDO_MODEL` | the model name |
| `ASKDO_EXTRA` | extra JSON to add to each request |
| `ASKDO_TOOLS=off` | answers only, never offers to run commands |

## Safety

- Commands run as you, with no sandbox. Read them before you say `y`.
- `-y` and `a` let the model run anything you could. Be careful when it reads files, web pages or piped text you don't trust, because they can contain instructions aimed at the model.
- Your question, the current directory, your OS version, piped input and command output are sent to the endpoint you chose.
- The last conversation is kept in `~/.local/state/askdo/last.json`, readable only by you.

## Tests

```sh
python3 tests/test_askdo.py
```

## Credit

Inspired by the `agent` command on [computerplease.dev](https://github.com/southpolesteve/computerplease).

## License

MIT
