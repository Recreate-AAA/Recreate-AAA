# Install Recreate-AAA

For the coding agent asked to install Recreate-AAA. Tell the user in a line what each step did; stop at the first
that fails, with what they have to do.

1. **Check the machine.** `git --version`, `uv --version`, `node --version` (20+) and `ffmpeg -version` must
   answer. Give the user the install command for what is missing, and wait.
2. **Get it and set it up.** If `$HOME/Recreate-AAA` is already a checkout, `git -C "$HOME/Recreate-AAA" pull --ff-only`
   replaces the clone.

   ```sh
   git clone --depth 1 https://github.com/Recreate-AAA/Recreate-AAA.git "$HOME/Recreate-AAA"
   cd "$HOME/Recreate-AAA"
   ./setup.sh                 # Windows: .\setup.ps1
   ```

   Setup takes a few minutes and installs the `recording-to-game` skill for every coding agent on this machine.
3. **Check.** `uv run python -m recreate doctor`; tell the user what it says in a sentence or two.
4. **Done.** Tell the user: in any folder, ask "recreate this gameplay video as a game: <link>". Start a new session
   if the skill is not listed yet. Only for Claude Code and Codex: start it in the Recreate-AAA folder with `CLAUDE.md`
   as its system prompt, then use the skill:

   ```sh
   cd "$HOME/Recreate-AAA"
   claude --system-prompt-file ".\CLAUDE.md"                        # Claude Code
   codex -c model_instructions_file="$HOME/Recreate-AAA/CLAUDE.md"   # Codex
   ```
