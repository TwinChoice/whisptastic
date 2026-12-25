# Copyright (C) 2026 TwinChoice
# SPDX-License-Identifier: GPL-3.0-or-later
# Whisptastic shell integration for fish, the counterpart of shell-init.sh. ./install.sh --shell-integration writes
# conf.d/whisptastic.fish, which sources this file, ./install.sh --no-shell-integration removes it. Plain claude,
# codex, agy, opencode and aider then start behind the dictation relay, as whisptastic-agent claude, codex-voice,
# agy-voice, opencode-voice and aider-voice do. Pi and OMP are not wrapped: their extensions bring dictation already.
# herdr starts as whisptastic-agent herdr does, so Right Ctrl reaches the agents in its panes.
# Only interactive shells get the functions. `command claude` skips the function once, WHISPTASTIC_NO_RELAY=1 for a
# whole shell.

if status is-interactive
    # NAME [ARGS...]: succeeds when this call should start behind the relay, the same rules as shell-init.sh.
    function __whisptastic_relay_wanted
        test -t 0; and test -t 1; or return 1
        test -z "$WHISPTASTIC_NO_RELAY"; and test -z "$WHISPTASTIC_RELAY"; or return 1
        # The launchers refuse to start without the user's own runtime folder (su keeps the first user's).
        test -n "$XDG_RUNTIME_DIR"; and test -d "$XDG_RUNTIME_DIR"; and test -O "$XDG_RUNTIME_DIR"; or return 1
        test -x "$HOME/.local/share/whisptastic/bin/agent-voice"; or return 1
        set -l args $argv[2..-1]
        if test "$argv[1]" = herdr
            __whisptastic_herdr_screen $args
            return
        end
        switch "$args[1]"
            case exec update login logout mcp plugin plugins acp server usage features models conversations run serve
                return 1
        end
        for arg in $args
            switch $arg
                case --
                    break  # what follows is the harness' prompt, not its options
                case --version -v --help -h -p --print
                    return 1
            end
        end
        return 0
    end

    # herdr ARGS...: succeeds when the call shows Herdr in this terminal. Its other commands talk to its server.
    function __whisptastic_herdr_screen
        test "$HERDR_ENV" != 1; or return 1  # Herdr refuses to start inside its own pane
        while set -q argv[1]
            switch $argv[1]
                case --session --remote --remote-keybindings
                    set -q argv[2]; or return 1
                    set -e argv[1..2]
                case '--session=*' '--remote=*' '--remote-keybindings=*' --handoff
                    set -e argv[1]
                case session
                    test "$argv[2]" = attach
                    return
                case '*'
                    return 1
            end
        end
        return 0
    end

    function __whisptastic_relay_start  # NAME [ARGS...]
        set -l name $argv[1]
        set -l bin "$HOME/.local/share/whisptastic/bin"
        set -l launch
        switch $name
            case claude herdr
                set launch "$bin/whisptastic-agent" $name
            case codex
                set launch "$bin/codex-voice"
            case '*'
                set launch "$bin/agent-voice" $name
        end
        # Herdr recognizes an agent by the programs in its pane's foreground job, which behind the relay are the
        # launcher and Python. HERDR_AGENT names the agent for it, for this command only. Herdr does not know Aider.
        if test "$HERDR_ENV" = 1; and test -z "$HERDR_AGENT"; and test $name != aider
            HERDR_AGENT=$name $launch $argv[2..-1]
        else
            $launch $argv[2..-1]
        end
    end

    function __whisptastic_route  # NAME [ARGS...]
        if __whisptastic_relay_wanted $argv
            __whisptastic_relay_start $argv
        else
            command $argv
        end
    end

    # A function of the user's with one of these names stays; one from this file (sourced twice) is redefined.
    for __whisptastic_name in claude codex agy opencode aider herdr
        if not functions -q $__whisptastic_name; or functions $__whisptastic_name | string match -q '*__whisptastic_route*'
            function $__whisptastic_name --wraps $__whisptastic_name --inherit-variable __whisptastic_name \
                    --description "$__whisptastic_name, with Whisptastic dictation"
                __whisptastic_route $__whisptastic_name $argv
            end
        end
    end
    set -e __whisptastic_name
end
