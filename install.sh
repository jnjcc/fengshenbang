#!/usr/bin/env bash

## Installs shared skills into ${home}/skills and creates one agent home per
## agent (${home}/.<agent>) holding its API-key .env file. Then writes the
## per-agent aliases to ${home}/env.sh and adds YACODE_AGENT_HOME plus a source
## line for that file to ~/.bashrc

## Usage: install.sh [home]
##   home defaults to ${YACODE_AGENT_HOME}, then ${HOME}.

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
SKILLS=("${SCRIPT_DIR}/fabao-zhaoyaojian")
AGENTS=("moliqing" "molihai")
## per-agent settings as YACODE_<agent>_<key>
SETTINGS=(
    "provider=openai"
    "model=google/gemma-4-e2b"
    "base_url=http://localhost:8090/v1"
)

quit() { printf 'error: %s\n' "$*" >&2; exit 1; }

## read_agent_config <name>
## Reads both provider keys silently, then each YACODE_<name>_<key> setting.
## An empty answer takes the default from SETTINGS. Settings are stored in
## globals of the same name for write_bashrc.
read_agent_config() {
    local name="$1"
    local entry var default value

    read -r -s -p "OPENAI_API_KEY for ${name}: " OPENAI_API_KEY
    printf '\n'
    read -r -s -p "ANTHROPIC_API_KEY for ${name}: " ANTHROPIC_API_KEY
    printf '\n'

    for entry in "${SETTINGS[@]}"; do
        var="YACODE_${name}_${entry%%=*}"
        default="${entry#*=}"
        read -r -p "${var} [${default}]: " value
        printf -v "${var}" '%s' "${value:-${default}}"
    done
}

## setup_agent <name> <home>
## Creates ${home}/.<name>/.env with the provider keys. Keys already present in an
## existing .env are preserved when the corresponding prompt is left empty.
setup_agent() {
    local name="$1" home="$2"
    local path="${home}/.${name}"
    local env_file="${path}/.env"

    mkdir -p "${path}" || quit "cannot create agent home: ${path}"
    chmod 700 "${path}"

    read_agent_config "${name}"

    local openai="${OPENAI_API_KEY:-}" anthropic="${ANTHROPIC_API_KEY:-}"
    if [[ -f "${env_file}" ]]; then
        [[ -z "${openai}" ]] &&
            openai="$(sed -n 's/^OPENAI_API_KEY=//p' "${env_file}" | tail -n1)"
        [[ -z "${anthropic}" ]] &&
            anthropic="$(sed -n 's/^ANTHROPIC_API_KEY=//p' "${env_file}" | tail -n1)"
    fi
    [[ -n "${openai}" ]] || quit "OPENAI_API_KEY is empty for ${name}"
    [[ -n "${anthropic}" ]] || quit "ANTHROPIC_API_KEY is empty for ${name}"

    (
        umask 077
        {
            printf 'OPENAI_API_KEY=%s\n' "${openai}"
            printf 'ANTHROPIC_API_KEY=%s\n' "${anthropic}"
        } >"${env_file}"
    )
    chmod 600 "${env_file}"
}

## write_env_file <home>
## Writes ${home}/env.sh holding one alias per agent, with each agent's
## YACODE_<agent>_<key> settings baked in and shell-quoted. The file holds no
## secrets, so it is world-readable; ~/.bashrc sources it.
write_env_file() {
    local home="$1"
    local env_file="${home}/env.sh"
    local name entry argname var body

    (
        umask 022
        {
            for name in "${AGENTS[@]}"; do
                ## alias body as shell code; settings are baked in, shell-quoted
                body="yacode --home=${home} --name=${name}"
                for entry in "${SETTINGS[@]}"; do
                    entry="${entry%%=*}"
                    argname="${entry//_/-}"
                    var="YACODE_${name}_${entry}"
                    body+=" --${argname}=$(printf '%q' "${!var}")"
                done
                body+=" --dangerously-skip-permissions --sandbox"
                printf "alias %s='%s'\n" "${name}" \
                       "$(printf '%s' "${body}" | sed "s/'/'\\\\''/g")"
            done
        } >"${env_file}"
    ) || quit "cannot write ${env_file}"
}

## write_bashrc <home>
## Writes a marked block to ~/.bashrc that exports YACODE_AGENT_HOME and sources
## ${home}/env.sh, which defines one alias per agent. An earlier block (or a bare
## YACODE_AGENT_HOME export from older installs) is replaced, so re-running the
## installer is safe.
write_bashrc() {
    local home="$1"
    local bashrc="${HOME}/.bashrc"
    local begin='## >>> fengshenbang >>>' end='## <<< fengshenbang <<<'
    local tmp

    touch "${bashrc}"
    tmp="$(mktemp)" || quit "cannot create temp file"
    awk -v beg="${begin}" -v end="${end}" '
        $0 == beg { skip = 1; next }
        $0 == end { skip = 0; next }
        !skip && !/^export YACODE_AGENT_HOME=/
    ' "${bashrc}" >"${tmp}"
    {
        printf '%s\n' "${begin}"
        printf 'export YACODE_AGENT_HOME=%q\n' "${home}"
        printf 'source %q\n' "${home}/env.sh"
        printf '%s\n' "${end}"
    } >>"${tmp}"
    ## write in place to keep the file's permissions and any symlink intact
    cat "${tmp}" >"${bashrc}"
    rm -f "${tmp}"
}

main() {
    [[ -t 0 ]] || quit "stdin is not a terminal; cannot prompt for API keys"

    local home="${1:-${YACODE_AGENT_HOME:-${HOME}}}"
    mkdir -p "${home}" || quit "cannot create home directory: ${home}"
    home="$(cd -- "${home}" && pwd)" || quit "cannot enter home directory: ${home}"

    mkdir -p "${home}/skills"
    mkdir -p "${home}/.fabao"
    local skill
    ## skills shared by all agents
    for skill in "${SKILLS[@]}"; do
        [[ -d "${skill}" ]] || quit "skill directory not found: ${skill}"
        cp -r "${skill}" "${home}/skills/" || quit "cannot copy skill: ${skill}"
    done

    local name
    for name in "${AGENTS[@]}"; do
        setup_agent "${name}" "${home}"
    done

    write_env_file "${home}"
    write_bashrc "${home}"

    printf 'fengshenbang installed under %s\n' "${home}"
    printf 'aliases (%s) written to %s; YACODE_AGENT_HOME and a source line for it\n' \
           "${AGENTS[*]}" "${home}/env.sh"
    printf 'written to %s; run `source ~/.bashrc` to load them\n' "${HOME}/.bashrc"
}

main "$@"
