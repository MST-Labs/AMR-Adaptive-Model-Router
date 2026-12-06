# Contributing to AMR

Thank you for testing AMR. Independent testing is exactly what this beta needs.

## Reporting a bug

Open an issue with the **Bug report** template and include:

1. AMR version (`amr status` shows it), Windows version, Python version, Claude Code version, and whether you used the CLI, the Desktop Code tab or Desktop Chat.
2. What you asked, what AMR selected, and which model answered (the AMR line after the answer, or `amr history`).
3. What you expected instead.
4. Steps to reproduce.

**Before you paste anything, remove personal data**: your Windows user name, folder paths, prompts you would not publish, tokens and e-mail addresses. Never paste the contents of `performance.db`, `state\` or your Claude configuration files.

Security problems: see [SECURITY.md](SECURITY.md) instead.

## Routing feedback

The most useful feedback is a request that was sent to the wrong model. Please give the request text (or a version without private details), the model AMR chose, and the model you think it needed. Such examples help build an independent test set.

## Changing code

1. Fork the repository and create a branch.
2. Keep the Python code standard-library only.
3. Run the offline tests; they make no model calls and do not touch your installation:

   ```powershell
   python src\model-router\router.py test
   ```

   and, for the mod, `claude plugin test src\mod\amr-dispatch`.
4. Do not tune the scoring rules on `tests\benchmark_sealed*.json`: those sets are for final checks only.
5. Describe in the pull request what you changed, why, and how you tested it. Do not claim results you have not measured.

## Licence of contributions

By contributing you agree that your contribution is licensed under the [MIT License](LICENSE).
