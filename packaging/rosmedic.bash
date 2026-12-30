# bash completion for rosmedic
_rosmedic() {
    local cur=${COMP_WORDS[COMP_CWORD]} prev=${COMP_WORDS[COMP_CWORD-1]} action=${COMP_WORDS[1]} i
    COMPREPLY=()
    if ((COMP_CWORD == 1)); then
        COMPREPLY=($(compgen -W "diagnose run fix view undo history doctor rules --help --version" -- "$cur"))
        return
    fi
    for ((i = 2; i < COMP_CWORD; i++)); do
        if [[ ${COMP_WORDS[i]} == -- ]]; then  # the rest is another command, so use its own completion
            if declare -F _command_offset >/dev/null; then _command_offset $((i + 1)); elif declare -F _comp_command_offset >/dev/null; then _comp_command_offset $((i + 1)); fi
            return
        fi
    done
    case $prev in
        --ai) COMPREPLY=($(compgen -W "off auto claude ollama" -- "$cur")); return ;;
        -f|--format) COMPREPLY=($(compgen -W "text json sarif" -- "$cur")); return ;;
        --max-risk) COMPREPLY=($(compgen -W "safe review" -- "$cur")); return ;;
    esac
    if [[ $cur == -* ]]; then
        local words="--workspace --distro --help"
        case $action in
            diagnose) words+=" --format --html --verbose --deep --ai --model --show-prompt" ;;
            run) words+=" --format --html --verbose --for --quiet --ai --model --show-prompt" ;;
            fix) words+=" --format --html --verbose --for --quiet --ai --model --show-prompt --yes --max-risk --dry-run --repeat --build-command --rounds" ;;
            view) words+=" --output --frame --open" ;;
            undo) words+=" --force" ;;
        esac
        COMPREPLY=($(compgen -W "$words" -- "$cur"))
    else
        COMPREPLY=($(compgen -f -- "$cur"))
    fi
}
complete -o filenames -F _rosmedic rosmedic
