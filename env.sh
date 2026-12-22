#!/bin/sh
# Writes .env from .env.example with new secrets. In an .env that is there already it only adds
# the variables that a newer version has brought.
set -eu
umask 077

new=no
[ -e .env ] || new=yes
touch .env
# A file that was edited by hand may end without a line break.
[ -z "$(tail -c 1 .env)" ] || echo >> .env

while IFS= read -r line; do
    name=${line%%=*}
    value=${line#*=}
    case $line in
        [A-Z]*=*) ;;
        *)
            [ "$new" = no ] || printf '%s\n' "$line" >> .env
            continue
            ;;
    esac
    if grep -q "^$name=" .env; then
        continue
    fi
    case $name in
        OFFICEIT_HOOK_TOKEN | OFFICEIT_LEAD_TOKEN | *_PASSWORD | N8N_ENCRYPTION_KEY)
            [ -n "$value" ] || [ "$name" = OFFICEIT_TRUNK_PASSWORD ] || value=$(openssl rand -hex 24)
            ;;
    esac
    printf '%s=%s\n' "$name" "$value" >> .env
    [ "$new" = yes ] || echo "added $name"
done < .env.example

if [ "$new" = yes ]; then
    echo "Wrote .env with new secrets."
fi
