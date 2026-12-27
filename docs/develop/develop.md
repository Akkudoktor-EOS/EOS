% SPDX-License-Identifier: Apache-2.0
(develop-page)=

# Development Guide

## Development Prerequisites

Have or
[create](https://docs.github.com/en/get-started/start-your-journey/creating-an-account-on-github)
a [GitHub](https://github.com/) account.

Make shure all the source installation prequistes are installed. See the
[installation guideline](#install-page) for a detailed list of tools.

Under Linux the [make](https://www.gnu.org/software/make/manual/make.html) tool should be installed
as we have a lot of pre-fabricated commands for it.

Install your favorite editor or integrated development environment (IDE):

- Full-Featured IDEs

  - [Eclipse + PyDev](https://www.pydev.org/)
  - [KDevelop](https://www.kdevelop.org/)
  - [PyCharm](https://www.jetbrains.com/pycharm/)
  - ...

- Code Editors with Python Support

  - [Visual Studio Code (VS Code)](https://code.visualstudio.com/)
  - [Sublime Text](https://www.sublimetext.com/)
  - [Atom / Pulsar](https://pulsar-edit.dev/)
  - ...

- Python-Focused or Beginner-Friendly IDEs

  - [Spyder](https://www.spyder-ide.org/)
  - [Thonny](https://thonny.org/)
  - [IDLE](https://www.python.org/downloads/)
  - ...

## Step 1 – Fork the Repository

[Fork the EOS repository](https://docs.github.com/en/pull-requests/collaborating-with-pull-requests/working-with-forks/fork-a-repo)
to your GitHub account.

Clone your fork locally and add the EOS upstream remote to track updates.

```{eval-rst}
.. tabs::

  .. tab:: Windows

     .. code-block:: powershell

        git clone https://github.com/<YOURUSERNAME>/EOS.git
        cd EOS
        git remote add eos https://github.com/Akkudoktor-EOS/EOS.git
        git config --global core.autocrlf false

  .. tab:: Linux

     .. code-block:: bash

        git clone https://github.com/<YOURUSERNAME>/EOS.git
        cd EOS
        git remote add eos https://github.com/Akkudoktor-EOS/EOS.git
```

Replace `<YOURUSERNAME>` with your GitHub username.

## Step 2 – Development Setup

This is recommended for developers who want to modify the source code and test changes locally.

### Step 2.1 – Create a Virtual Environment

```{eval-rst}
.. tabs::

  .. tab:: Windows

     .. code-block:: powershell

        uv sync --extra dev

  .. tab:: Linux

     .. code-block:: bash

        uv sync --extra dev

  .. tab:: Linux Make

     .. code-block:: bash

        make install
```

### Step 2.2 - Install pre-commit

Our code style and commit message checks use [`pre-commit`](https://pre-commit.com).

```{eval-rst}
.. tabs::

  .. tab:: Windows

     .. code-block:: powershell

        pre-commit install
        pre-commit install --hook-type commit-msg --hook-type pre-push

  .. tab:: Linux

     .. code-block:: bash

        pre-commit install
        pre-commit install --hook-type commit-msg --hook-type pre-push
```

## Step 3 - Run EOS

Make EOS accessible at [http://localhost:8503/docs](http://localhost:8503/docs) and EOSdash at
[http://localhost:8504](http://localhost:8504).

### Option 1 – Using Python Virtual Environment

```{eval-rst}
.. tabs::

  .. tab:: Windows

     .. code-block:: powershell

        uv run python -m akkudoktoreos.server.eos

  .. tab:: Linux

     .. code-block:: bash

        uv run python -m akkudoktoreos.server.eos

  .. tab:: Linux Make

     .. code-block:: bash

        make run
```

To have full control of the servers during development you may start the servers independently -
e.g. in different terminal windows. Don't forget to activate the virtual environment in your
terminal window.

:::{admonition} Note
:class: note
If you killed or stopped the servers shortly before, the ports may still be occupied by the last
processes. It may take more than 60 seconds until the ports are released.
:::

You may add the `--reload true` parameter to have the servers automatically restarted on source code
changes. It is best to also add `--startup_eosdash false` to EOS to prevent the automatic restart
interfere with the EOS server trying to start EOSdash.

<!-- pyml disable line-length -->
```{eval-rst}
.. tabs::

  .. tab:: Windows

     .. code-block:: powershell

        uv run python -m akkudoktoreos.server.eosdash --host localhost --port 8504 --log_level DEBUG --reload true

  .. tab:: Linux

     .. code-block:: bash

        uv run python -m akkudoktoreos.server.eosdash --host localhost --port 8504 --log_level DEBUG --reload true

  .. tab:: Linux Make

     .. code-block:: bash

        make run-dash-dev
```

```{eval-rst}
.. tabs::

  .. tab:: Windows

     .. code-block:: powershell

        uv run python -m akkudoktoreos.server.eos --host localhost --port 8503 --log_level DEBUG --startup_eosdash false --reload true

  .. tab:: Linux

     .. code-block:: bash

        uv run python -m akkudoktoreos.server.eos --host localhost --port 8503 --log_level DEBUG --startup_eosdash false --reload true

  .. tab:: Linux Make

     .. code-block:: bash

        make run-dev
```
<!-- pyml enable line-length -->

### Option 2 – Using Docker

#### Step 3.1 – Build the Docker Image

```{eval-rst}
.. tabs::

  .. tab:: Windows

     .. code-block:: powershell

        docker build -t akkudoktoreos .

  .. tab:: Linux

     .. code-block:: bash

        docker build -t akkudoktoreos .
```

#### Step 3.2 – Run the Container

```{eval-rst}
.. tabs::

  .. tab:: Windows

     .. code-block:: powershell

        docker run -d `
          --name akkudoktoreos `
          -p 8503:8503 `
          -p 8504:8504 `
          -e OPENBLAS_NUM_THREADS=1 `
          -e OMP_NUM_THREADS=1 `
          -e MKL_NUM_THREADS=1 `
          -e EOS_SERVER__HOST=0.0.0.0 `
          -e EOS_SERVER__PORT=8503 `
          -e EOS_SERVER__EOSDASH_HOST=0.0.0.0 `
          -e EOS_SERVER__EOSDASH_PORT=8504 `
          --ulimit nproc=65535:65535 `
          --ulimit nofile=65535:65535 `
          --security-opt seccomp=unconfined `
          akkudoktoreos

  .. tab:: Linux

     .. code-block:: bash

          docker run -d \
            --name akkudoktoreos \
            -p 8503:8503 \
            -p 8504:8504 \
            -e OPENBLAS_NUM_THREADS=1 \
            -e OMP_NUM_THREADS=1 \
            -e MKL_NUM_THREADS=1 \
            -e EOS_SERVER__HOST=0.0.0.0 \
            -e EOS_SERVER__PORT=8503 \
            -e EOS_SERVER__EOSDASH_HOST=0.0.0.0 \
            -e EOS_SERVER__EOSDASH_PORT=8504 \
            --ulimit nproc=65535:65535 \
            --ulimit nofile=65535:65535 \
            --security-opt seccomp=unconfined \
            akkudoktoreos
```

#### Step 3.3 – Manage the Container

```{eval-rst}
.. tabs::

  .. tab:: Windows

     .. code-block:: powershell

        docker logs -f akkudoktoreos
        docker stop akkudoktoreos
        docker start akkudoktoreos
        docker rm -f akkudoktoreos

  .. tab:: Linux

     .. code-block:: bash

        docker logs -f akkudoktoreos
        docker stop akkudoktoreos
        docker start akkudoktoreos
        docker rm -f akkudoktoreos
```

For detailed Docker instructions, refer to [Installation Guideline](install-page)

### Step 4 - Create the changes

#### Step 4.1 - Create a development branch

Create a local development branch and make it know on your GitHub repo.

```bash
git checkout -b <MY_DEVELOPMENT_BRANCH>
git push --set-upstream origin <MY_DEVELOPMENT_BRANCH>
```

Replace `<MY_DEVELOPMENT_BRANCH>` with the development branch name. The branch name shall be of the
format (feat|fix|chore|docs|refactor|test)/[a-z0-9._-]+, e.g:

- feat/my_cool_new_feature
- fix/this_annoying_bug
- ...

#### Step 4.2 – Edit the sources

Use your fovourite editor or IDE to edit the sources.

##### Styles of EOSdash

EOSdash serves its scripts and stylesheets itself, from `src/akkudoktoreos/server/dash/assets/vendor`.
The stylesheets have only the Tailwind and daisyUI classes that the code uses. After you use a new
class in EOSdash, or update MonsterUI, build them again and commit the result:

```bash
make dash-assets
```

CI fails if you forget it. If two branches change the stylesheets, do not merge them by hand, run the
command again. Tailwind finds a class only if its complete name is in the code, so write
`"text-red" if error else "text-green"` instead of `f"text-{color}"`.

#### Step 4.3 - Check the source code for correct format

```{eval-rst}
.. tabs::

  .. tab:: Windows

     .. code-block:: powershell

        pre-commit run --all-files

  .. tab:: Linux

     .. code-block:: bash

        pre-commit run --all-files

  .. tab:: Linux Make

     .. code-block:: bash

        make format
```

#### Step 4.4 - Test the changes

At a minimum, you should run the module tests:

```{eval-rst}
.. tabs::

  .. tab:: Windows

     .. code-block:: powershell

        uv run pytest -vs --cov src --cov-report term-missing

  .. tab:: Linux

     .. code-block:: bash

        uv run pytest -vs --cov src --cov-report term-missing

  .. tab:: Linux Make

     .. code-block:: bash

        make test
```

:::{admonition} Note
:class: Note
Depending on your changes you may also have to change the version.py and documentation files. Do as
suggested by the tests. You may ignore the version.py and documentation changes up until you
finalize your change.
:::

You should also run the system tests. These include additional tests that interact with real
resources:

```{eval-rst}
.. tabs::

  .. tab:: Windows

     .. code-block:: powershell

        uv run pytest --system-test -vs --cov src --cov-report term-missing

  .. tab:: Linux

     .. code-block:: bash

        uv run pytest --system-test -vs --cov src --cov-report term-missing

  .. tab:: Linux Make

     .. code-block:: bash

        make test-system
```

If you change EOSdash, also run the browser tests. They start EOS and EOSdash and check the
pages in a headless Chromium browser, e.g. that every page renders in light and dark mode without
JavaScript errors. The browser has to be installed once:

```{eval-rst}
.. tabs::

  .. tab:: Windows

     .. code-block:: powershell

        uv run --extra dev playwright install chromium
        uv run --extra dev pytest --browser-test -m browser -vs

  .. tab:: Linux

     .. code-block:: bash

        uv run --extra dev playwright install --with-deps chromium
        uv run --extra dev pytest --browser-test -m browser -vs

  .. tab:: Linux Make

     .. code-block:: bash

        sudo $(which uv) run --extra dev playwright install-deps chromium
        make test-browser
```

On Linux the browser needs system libraries. Install them once with `--with-deps` or
`install-deps` (requires root). On Windows no system libraries are needed. Without
`--browser-test` the browser tests are skipped.

To do profiling use:

```{eval-rst}
.. tabs::

  .. tab:: Windows

     .. code-block:: powershell

        uv run python -m cProfile -s tottime -m pytest -q tests/test_optimizationcompatibility.py

  .. tab:: Linux

     .. code-block:: bash

        uv run python -m cProfile -s tottime -m pytest -q tests/test_optimizationcompatibility.py

  .. tab:: Linux Make

     .. code-block:: bash

        make test-profile
```

#### Step 4.5 - Commit the changes

If users notice your change, describe it in a new file `changelog.d/<name>.<category>.md`. Do not edit
`CHANGELOG.md`. See `changelog.d/README.md` for the categories and an example.

Add the changed and new files to the commit.

Create a commit.

### Step 5 - Pull request

Before creating a pull request assure the changes are based on the latest EOS upstream.

Update your local main branch:

```bash
git checkout main
git pull eos main
```

Switch back to your local development branch and rebase to main.

```bash
git checkout <MY_DEVELOPMENT_BRANCH>
git rebase -i main
```

During rebase you can also squash your changes into one (preferred) or a set of commits that have
proper commit messages and can easily be reviewed.

After rebase run the tests once again.

If everything is ok push the commit(s) to your fork on Github.

```bash
git push -f origin
```

If your push by intention does not comply to the rules you can skip the verification by:

```bash
git push -f --no-verify origin
```

<!-- pyml disable line-length -->
Once ready, [submit a pull request](https://docs.github.com/en/pull-requests/collaborating-with-pull-requests/proposing-changes-to-your-work-with-pull-requests/creating-a-pull-request-from-a-fork)
with your fork to the [Akkudoktor-EOS/EOS@master](https://github.com/Akkudoktor-EOS/EOS) repository.
<!-- pyml enable line-length -->

## Developer Tips

### Keep Your Fork Updated

Regularly pull changes from the eos repository to avoid merge conflicts:

```{eval-rst}
.. tabs::

  .. tab:: Windows

     .. code-block:: powershell

        git checkout main
        git pull eos main
        git push origin

  .. tab:: Linux

     .. code-block:: bash

        git checkout main
        git pull eos main
        git push origin
```

Rebase your development branch to the latest eos main branch.

```{eval-rst}
.. tabs::

  .. tab:: Windows

     .. code-block:: powershell

        git checkout  <MY_DEVELOPMENT_BRANCH>
        git rebase -i main

  .. tab:: Linux

     .. code-block:: bash

        git checkout  <MY_DEVELOPMENT_BRANCH>
        git rebase -i main
```

### Create Feature Branches

Work in separate branches for each feature or bug fix:

```{eval-rst}
.. tabs::

  .. tab:: Windows

     .. code-block:: powershell

        git checkout -b feat/my-feature

  .. tab:: Linux

     .. code-block:: bash

        git checkout -b feat/my-feature
```

### Run Tests Frequently

Ensure your changes do not break existing functionality:

```{eval-rst}
.. tabs::

  .. tab:: Windows

     .. code-block:: powershell

        uv run pytest -vs --cov src --cov-report term-missing

  .. tab:: Linux

     .. code-block:: bash

        uv run pytest -vs --cov src --cov-report term-missing

  .. tab:: Linux Make

     .. code-block:: bash

        make test
```

### Keep Tests Fast

Keep the test suite small and each test case fast. The rules for the tests you add or change are in
`ai/skills/testing/SKILL.md`, section "Size and runtime of the suite", with the limits for the
variants of a test function and the runtime of a case. In short:

- Look for an existing test and extend it before writing a new one. One fault needs one test.
- Do not `parametrize` the full cartesian product of independent axes.
- Do not wait in real time (no `sleep` or wait loops); use synthetic timestamps instead.
- Remove the tests of behavior that a change replaces, and name them in the pull request.

CI checks the limit for the variants. The `test-checks` job fails if a test function has more than
eight variants, its docstring does not give the reason in a line `Variants: <reason>`, and it is
not on the list below. The variants are the tests that pytest collects for the function, so the
parameters of a fixture and of the class count as well. A reason is that the variants follow the
code under test, e.g. one per provider, not that independent values are combined. The check only
looks for the text; whether the reason holds is a question for the review.

The test functions that had more variants when the check was introduced are listed with their
number in `scripts/test_budget.json`. They get no further variant. The list only gets shorter: do
not add an entry or raise a number. The check does not compare the list with the one before, so a
pull request that has to do it, e.g. a revert, says why. Run the check with:

```bash
uv run python scripts/check_test_budget.py
```

It collects all tests and does not run them. An entry of the list that is no longer needed or too
high fails the check as well: after you removed variants from a listed test, gave it a reason in
its docstring or removed the test, run the check with `--update` and commit the list. After you
renamed or moved a listed test, rename its entry in the list by hand.

The check needs every test. It stops if pytest skips a module at import, e.g. with
`pytest.importorskip`, or deselects tests through its configuration: skip such tests with a
`skipif` marker instead. It does not notice a file that the configuration of pytest ignores, or a
test that a hook drops without reporting it.

With `--base origin/main` the check also prints how many test functions the commits of the branch
add and remove. It warns if they add over 30 more than they remove.

The CI logs of the `test-shard` and `test-server` jobs list their 25 slowest tests
(`--durations=25`). The Sphinx documentation build and the Docker checks run in other CI
jobs. Run them locally with `uv run pytest --finalize -m docs` and
`uv run pytest --finalize -m docker` (the Docker checks need a running Docker engine).

The Sphinx build resolves Python cross-references through the local extension
`docs/_ext/pyxrefindex.py`. It answers a search that Sphinx runs over all documented objects from
an index; the generated pages stay the same (see
[sphinx-doc/sphinx#11282](https://github.com/sphinx-doc/sphinx/issues/11282)). The extension is
only active for the Sphinx version it was verified with. After a Sphinx update, `TestPyXrefIndex`
in `tests/test_docsphinx.py` fails until the version in the extension is raised.

The documentation test builds with up to four parallel jobs (`sphinx-build -j`), and so do
`make docs` and `make read-docs`, which run this test. A parallel build can link a cross-reference
with an ambiguous name to another object of the same name than a build with one process.

The generated pages of the EOS API take nearly all of the build time. With `EOS_DOCS_API=0` in the
environment the build leaves them out. The job `test-checks` of a pull request does so, unless the
pull request changes how these pages are generated. On `main` it builds every page. The published
documentation comes from Read the Docs, always with these pages.

CI runs every test exactly once, spread over several jobs:

- `test-shard`: the tests that do not start a server, in four shards of about equal runtime, each
  with pytest-xdist on all cores of its runner.
- `test-server`: the tests with the `eos_server` marker, one after the other.
- `test-checks`: the short checks one after the other. It fails if these parts do not add up to
  the tests of one plain run, if the marker of the server tests is no longer derived from the
  fixture, if a test function breaks the limit for its variants (see above), or if the browser
  tests or the Sphinx build fail.
- `docker-test`: the release packaging and the Docker checks.
- `test`: prints the coverage report of all parts. It is the required check and fails if one of
  these jobs failed.

`make test-ci` runs the tests of the jobs `test-server`, `test-shard` and `docker-test` and the
Sphinx build of `test-checks` locally, with the markers and options of these jobs and one part
after the other: the server tests, the other tests with pytest-xdist (not split into shards), the
Sphinx build and the Docker checks. It prints the coverage report of the first two parts and stops
at the first part that fails. The browser tests of `test-checks` have their own target,
`make test-browser`.

The parallel part of `make test-ci` starts one worker per core, but at most eight. Without the
limit a machine with many cores can run out of memory or threads: a machine with 32 cores and
16 GB of memory did, and passed with eight workers. Change the limit with
`make test-ci TEST_CI_MAX_WORKERS=<n>`. CI is not affected: its jobs call pytest themselves, on
runners with four cores.

The coverage report of the `test` job is combined from the parts. It differs from the report of
one plain run in a few lines, and not in exactly the same ones in every run: lines that are only
executed when a test finds state left by an earlier test of the same process. With pytest-xdist
the order of the tests in a worker changes from run to run. When the layout was introduced, three
runs missed 4523 to 4525 statements out of 26154, one plain run 4522.

`scripts/shard_test_files.py` distributes the test modules to the shards by the runtimes in
`scripts/test_durations.json`. Outdated runtimes only cost balance; a module without an entry
counts one second. To rebalance, download the `junit-shard-*` artifacts of a CI run and call
`uv run python scripts/shard_test_files.py --update junit-shard-*.xml`. Take the reports of a CI
run: runtimes measured on another machine do not fit the CI runner. After a run in which all
shards passed, the `test` job prints the test seconds of every shard, summed over all workers of
pytest-xdist. It warns when the heaviest shard carries more than 1.3 times the mean and an update
would help. A shard normally takes less time than this sum, and the report does not show a shard
that is slow because its long tests ran one after the other in one worker.

CI measures coverage with the `sys.monitoring` core of coverage.py (`COVERAGE_CORE=sysmon`).
The report is the same as with the default tracer, but a coverage run takes about a third less
time. Set the variable for local coverage runs as well. On Python 3.13 this core does not measure
branch coverage: with `--cov-branch`, coverage.py falls back to the default tracer.

Run the tests in parallel with `uv run pytest -n auto --dist loadgroup` (pytest-xdist). The tests
that start a real EOS or EOSdash server listen on fixed ports and must not run next to each
other. They carry the `eos_server` marker, set automatically for every test that uses the
`xprocess` fixture, and share one xdist group, which `--dist loadgroup` keeps on one worker.
Without `--dist loadgroup` these tests collide. Give a test that binds the ports without the
fixture the marker itself (`@pytest.mark.eos_server`).

`-n auto` starts one worker per core. On a machine with many cores, limit the workers with
`--maxprocesses=<n>`, or set the environment variable `PYTEST_XDIST_AUTO_NUM_WORKERS=<n>`, which
replaces the number of cores that `-n auto` detects. `--maxprocesses` also limits a number set by
the variable, so in `make test-ci` the variable can only lower the number of workers.

### Follow Coding Standards

Keep your code consistent with existing style and conventions.

#### Keep Python Docstrings RST Compatible

The docstrings will be parsed by Sphinx in automatic documentation generation.

### Use Issues for Discussion

Before making major changes, open an issue or discuss with maintainers.

### Document Changes

Update docstrings, comments, and any relevant documentation.

### Start or Reopen the Home Assistant Dev Container in VS Code

### 1. Open Visual Studio Code

Start Visual Studio Code.

### 2. Open the Command Palette

Open the Command Palette:

- **Windows / Linux:** `Ctrl + Shift + P`
- **macOS:** `Cmd + Shift + P`

### 3. Reopen the Workspace in the Dev Container

In the Command Palette, select:

```text
Dev Containers: Reopen in Container
```

VS Code will:

- Build the dev container (if required)
- Start the container
- Reopen the workspace inside the container

### 4. Start Home Assistant

Open the Command Palette again and select:

```text
Dev Terminal: Run Task... → Start Home Assistant
```

:::{admonition} Note
:class: note
Startup may take several minutes while the Home Assistant Supervisor initializes.
:::

If startup fails you may retry with container rebuild before:

```text
Dev Containers: Rebuild Container without Cache
```

### 5. Open Home Assistant

Once startup is complete, open your browser and navigate to:

```text
http://localhost:7123/
```

If this is your first start, complete the standard Home Assistant onboarding process.

### 6. Install the Local Akkudoktor-EOS Add-on

#### 6.1 Open the Add-on Store

In Home Assistant, navigate to:

```text
Settings → Add-ons → Add-on Store
```

Open the top-right menu (⋮), then select:

```text
Repositories → Local add-ons
```

Choose **Akkudoktor-EOS**.

#### 6.2 Install the Add-on

The Akkudoktor-EOS add-on is automatically available.
Click **Install** to begin installation.

#### 6.3 Start the Add-on

After installation completes, click **Start** in the add-on panel.

#### 6.4 Open the EOS Web Interface

In the add-on panel, click **Open Web UI** to access the EOS dashboard.

#### 6.5 Configure EOS (Optional)

In the EOS dashboard, navigate to:

```text
Config
```

to adjust configuration settings as needed.
