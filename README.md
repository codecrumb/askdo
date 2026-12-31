# askdo

Ask a quick question, or have a small task done, from any shell.

```
$ askdo "how do I see what is using port 3000?"
lsof -i :3000

$ askdo "how much space do my logs take?"
● $ du -sh ~/Library/Logs
  run it? [Y]es, [a]ll, [n]o, or say what to do instead: y
  │ 212M	/Users/me/Library/Logs
Your logs take 212 MB.
```

It is one Python file with no dependencies. It works with your own key and any OpenAI-compatible or Anthropic-compatible endpoint, and it asks before it runs anything. It is a quick helper, not a full coding agent.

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

Then choose your provider, key and model:

```sh
askdo --setup
```

It knows DeepSeek, OpenAI, Anthropic, OpenRouter, Groq, Gemini, Mistral, xAI and Ollama, and takes the URL of any other endpoint. It lists the provider's models, and you can type part of a name to find one.

Run it again to switch. It remembers every provider you set up, so Enter keeps the saved key and model.

## Use

```sh
askdo "how do I do X?"           # ask, or give it a task
askdo                            # open a > prompt: no quotes needed, keep chatting
askdo -c "follow-up"             # continue the last conversation
askdo -t claude                  # move the last conversation to Claude Code
some-command | askdo "why does this fail?"
```

| Option | What it does |
|---|---|
| `-c`, `--continue` | continues the last conversation, from any terminal. Without it, each question starts a new one |
| `-t`, `--to TOOL` | opens `claude`, `codex`, `hermes` or `opencode` with the last conversation. You can add a next step: `askdo -t claude "now fix it"` |
| `-r`, `--reset` | forgets the last conversation |
| `-y`, `--yes` | runs commands without asking first |
| `-m`, `--model MODEL` | uses another model this once |
| `-n`, `--notes` | opens your notes in your editor |
| `--setup` | chooses or switches the provider, key and model |
| `--alias` | zsh only: adds an alias to `.zshrc`, so `?` and `*` work without quotes |

Options go before the text. Quote text that contains shell characters such as `'`, `?`, `;` or `$`, or use the `>` prompt.

When it wants to run a command, answer:

| Answer | What happens |
|---|---|
| `y` or Enter | runs it |
| `a` | runs it, and everything else for this question |
| `n` | skips it |
| anything else | skips it, and tells the model what you typed, such as `use brew instead` |

## Settings

`--setup` writes `~/.config/askdo/config`. Environment variables with the same names win over the file.

| Setting | Meaning |
|---|---|
| `ASKDO_API_KEY` | your key |
| `ASKDO_BASE_URL` | the endpoint, including `/v1` if it has one. Default: `https://api.deepseek.com` |
| `ASKDO_MODEL` | the model name |
| `ASKDO_API` | what the endpoint speaks: `openai` (default), `openai-responses` or `anthropic` |
| `ASKDO_EXTRA` | extra JSON to add to each request, such as `{"max_tokens": 32000}` |
| `ASKDO_TOOLS=off` | answers only, never offers to run commands |
| `ASKDO_ENTER=no` | Enter skips a command instead of running it |

`openai` is Chat Completions, which most providers speak. Newer OpenAI models only use tools through `openai-responses`, so `--setup` picks that for OpenAI.

`--setup` also keeps every provider you set up, with its key, in `~/.config/askdo/providers.json`, readable only by you. A key is only ever sent to its own endpoint.

## Notes

askdo doesn't remember things by itself. Put what it should always know in `~/.config/askdo/notes.md` (`askdo -n` opens it), such as "I use zsh and Homebrew". The first 4,000 characters go with every request.

If the current directory has an `AGENTS.md`, askdo is told to read it before working on the files there.

## Safety

- Commands run as you, with no sandbox. Read them before you press Enter.
- `-y` and `a` let the model run anything you could. Be careful when it reads files, web pages or piped text you don't trust, because they can contain instructions aimed at the model.
- Your question, your notes, the current directory, your OS version, piped input and command output are sent to the endpoint you chose.
- The last conversation is kept in `~/.local/state/askdo/last.json`, readable only by you. `--to` puts a copy in `handoff/` next to it, and the tool you name sends it to its own model. `--reset` deletes both.

## Tests

```sh
python3 tests/test_askdo.py
```

## Credit

Inspired by the `agent` command on [computerplease.dev](https://github.com/southpolesteve/computerplease).

## License

MIT
