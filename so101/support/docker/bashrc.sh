# Sourced from /etc/bash.bashrc for every interactive docker exec shell.
if [[ -t 1 && ${TERM:-dumb} != dumb && -z ${NO_COLOR:-} ]]; then
    PS1='\[\e[32m\]\u@so101\[\e[0m\]:\[\e[36m\]${PWD}\[\e[0m\]\$ '
else
    PS1='\u@so101:${PWD}\$ '
fi
