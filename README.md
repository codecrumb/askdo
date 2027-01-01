<p align="center">
  <img src="https://raw.githubusercontent.com/codecrumb/askdo/main/assets/icon.png" width="128" alt="askdo icon: a question mark joined to a > prompt">
</p>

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

It is one Python file with no dependencies. It works with your own key and any OpenAI-compatible or Anthropic-compatible endpoint. It can run commands, read, write and edit files, and search the web, and it asks first (only reading files in the current directory needs no answer). It is a quick helper, not a full coding agent.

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
askdo -s                         # choose an older conversation to continue
askdo -t claude                  # move the last conversation to Claude Code
askdo --why                      # run your last command again and explain the error
some-command 2>&1 | askdo "why does this fail?"
```

| Option | What it does |
|---|---|
| `-c`, `--continue` | continues the last conversation of this terminal, or the newest one from any terminal if this one has none. Without it, each question starts a new one |
| `-s`, `--sessions` | shows the last 10 conversations, to choose one to continue. Works with `-t` too. `-l`, `--list` and `--history` do the same |
| `-w`, `--why [COMMAND]` | runs your last command again, or the one you give, and explains what went wrong. See below |
| `-u`, `--undo` | takes back the file changes of the last question that made any. Repeat it to go further back |
| `-e`, `--edit` | changes files in the current directory without asking, this once |
| `-t`, `--to TOOL` | opens `claude`, `codex`, `hermes` or `opencode` with the last conversation. You can add a next step: `askdo -t claude "now fix it"` |
| `-r`, `--reset` | forgets all saved conversations |
| `-y`, `--yes` | does everything without asking first |
| `-m`, `--model MODEL` | uses another model this once |
| `-n`, `--notes` | opens your notes in your editor |
| `--setup` | chooses or switches the provider, key and model |
| `--alias` | zsh only: adds an alias to `.zshrc`, so `?` and `*` work without quotes and `--why` knows your last command |

Options go before the text. Quote text that contains shell characters such as `'`, `?`, `;` or `$`, or use the `>` prompt.

When it wants to run a command, open or change a file, or use the web, it shows you what and asks. For a file change you see the changed lines. Answer:

| Answer | What happens |
|---|---|
| `y` or Enter | does it |
| `a` | does it, and everything else for this question |
| `n` | skips it |
| `d` | shows all of a file change that was too long to show. For those, Enter does this instead of approving |
| anything else | skips it, and tells the model what you typed, such as `use brew instead` |

`a` and `-y` end with the question. To continue a conversation and allow everything again, use `askdo -y -c "..."`.

### The current directory

askdo reads files in the current directory, and the folders in it, without asking. It still asks when you are in your home directory or above it, and for hidden files (such as `.env`) and names that suggest a secret. Commands always ask, even harmless ones.

`-e` also lets it change files there without asking, under the same limits. To always have that, set `ASKDO_FOLDER=edit`. To be asked about everything, set `ASKDO_FOLDER=ask`.

### Why did that fail?

`askdo --why` shows your last command, and runs it again if you say yes, because the terminal does not keep its output. Say no if it is not safe to run twice.

A program cannot see your last command by itself, so in zsh run `askdo --alias` once. In bash, add this to `~/.bashrc`:

```sh
alias askdo='ASKDO_LAST=$(fc -ln -1) askdo'
```

Without that, use `askdo --why some-command`. The command runs in a new shell, without your aliases and functions.

After 16 rounds of work on one question it asks whether to keep going. With `-y` it stops there, and `askdo -c "keep going"` goes on.

## Settings

`--setup` writes `~/.config/askdo/config`. Environment variables with the same names win over the file.

| Setting | Meaning |
|---|---|
| `ASKDO_API_KEY` | your key |
| `ASKDO_BASE_URL` | the endpoint, including `/v1` if it has one. Default: `https://api.deepseek.com` |
| `ASKDO_MODEL` | the model name |
| `ASKDO_API` | what the endpoint speaks: `openai` (default), `openai-responses` or `anthropic` |
| `ASKDO_EXTRA` | extra JSON to add to each request, such as `{"max_tokens": 32000}` |
| `ASKDO_TOOLS=off` | answers only: no commands, files or web |
| `ASKDO_WEB=off` | no web search or web pages |
| `ASKDO_TAVILY_KEY` | your own Tavily key, see below |
| `ASKDO_ENTER=no` | Enter means no instead of yes |
| `ASKDO_FOLDER` | what it may do in the current directory without asking: `read` (default), `edit` or `ask` |

`openai` is Chat Completions, which most providers speak. Newer OpenAI models only use tools through `openai-responses`, so `--setup` picks that for OpenAI.

`--setup` also keeps every provider you set up, with its key, in `~/.config/askdo/providers.json`, readable only by you. A key is only ever sent to its own endpoint.

## Web

askdo searches and reads web pages through [Tavily](https://tavily.com). It works without a key, up to a free limit that is sometimes used up. If you see that often, get a free key at [app.tavily.com](https://app.tavily.com) and add `ASKDO_TAVILY_KEY=...` to `~/.config/askdo/config`.

## Notes

askdo doesn't remember things by itself. Put what it should always know in `~/.config/askdo/notes.md` (`askdo -n` opens it), such as "I use zsh and Homebrew". The first 4,000 characters go with every request.

If the current directory has an `AGENTS.md`, askdo is told to read it before working on the files there.

## Safety

- Commands run as you, with no sandbox. Read them before you press Enter.
- Long file changes are first shown only in part. askdo says so, and Enter then shows the rest instead of approving.
- `--undo` covers the write and edit tools, not what commands do. It leaves a file alone if it changed since. To make it work, old versions of files are kept in `~/.local/state/askdo/undo/`, readable only by you: from the last 10 questions that changed any, for at most 30 days, and about 20 MB in total.
- Files in the current directory can be read, and so sent to your endpoint, without a question. `ASKDO_FOLDER=ask` turns that off.
- `-y` and `a` let the model do anything you could. Be careful when it reads files, web pages or piped text you don't trust, because they can contain instructions aimed at the model.
- Your question, your notes, the current directory, your OS version, piped input, command output and the files it reads are sent to the endpoint you chose.
- Web searches and the addresses of pages it opens are sent to Tavily. `ASKDO_WEB=off` turns that off.
- The last 10 conversations are kept in `~/.local/state/askdo/conversations/`, readable only by you. `--to` puts a copy in `handoff/` next to it, and the tool you name sends it to its own model. `--reset` deletes all of these, but not the undo files.
- Piped input over 64,000 characters is cut in the middle, and in long conversations older output is shortened. askdo says when it does either.

## Tests

```sh
python3 tests/test_askdo.py
```

## Credit

Inspired by the `agent` command on [computerplease.dev](https://github.com/southpolesteve/computerplease).

## License

MIT
