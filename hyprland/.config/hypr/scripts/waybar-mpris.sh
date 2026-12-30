#!/usr/bin/env bash
set -u

active_player() {
    local player
    local first_player=""
    local status

    while IFS= read -r player; do
        [[ -n $player ]] || continue
        status=$(playerctl --player="$player" status 2>/dev/null || true)
        [[ -n $first_player ]] || first_player=$player
        if [[ $status == "Playing" ]]; then
            printf '%s\n' "$player"
            return
        fi
    done < <(playerctl -l 2>/dev/null)

    printf '%s\n' "$first_player"
}

if ! command -v playerctl >/dev/null 2>&1; then
    printf '%s\n' '{"text":"󰝛 No media","class":"idle","tooltip":"playerctl is unavailable"}'
    exit 0
fi

player=$(active_player)
if [[ -z $player ]]; then
    printf '%s\n' '{"text":"󰝛 No media","class":"idle","tooltip":"No MPRIS player is available"}'
    exit 0
fi

if (($# > 0)); then
    case $1 in
    play-pause | previous | next)
        exec playerctl --player="$player" "$1"
        ;;
    *)
        exit 2
        ;;
    esac
fi

status=$(playerctl --player="$player" status 2>/dev/null || true)
case $status in
Playing)
    icon="󰏤"
    class="playing"
    ;;
Paused)
    icon="󰐊"
    class="paused"
    ;;
*)
    icon="󰐊"
    class="idle"
    ;;
esac

if [[ -z $status ]]; then
    printf '%s\n' '{"text":"󰝛 No media","class":"idle","tooltip":"Player unavailable"}'
    exit 0
fi

# Fetch the track fields together. Unit separators keep embedded newlines intact;
# reject ambiguous frames. Query position separately to distinguish missing from zero.
metadata=$(playerctl --player="$player" metadata \
    --format $'{{title}}\x1f{{artist}}\x1f{{album}}\x1f{{mpris:length}}' 2>/dev/null || true)
position=
if [[ $status == Playing || $status == Paused ]]; then
    position=$(playerctl --player="$player" position 2>/dev/null || true)
fi

jq -cn --arg icon "$icon" --arg class "$class" --arg player "$player" \
    --arg status "$status" --arg metadata "$metadata" --arg position "$position" '
    def clean: gsub("[[:space:][:cntrl:]\u202a-\u202e\u2066-\u2069]+"; " ") | sub("^ +"; "") | sub(" +$"; "");
    def escape: gsub("&"; "&amp;") | gsub("<"; "&lt;") | gsub(">"; "&gt;");
    def shorten($max): if length > $max then .[:($max - 1)] + "…" else . end;
    def player_label:
        split(".")[0]
        | if . == "spotify" then "Spotify"
          elif . == "vlc" then "VLC"
          elif . == "mpv" then "mpv"
          else ascii_upcase[:1] + .[1:] end;
    def span($attrs): "<span \($attrs)>\(.)</span>";
    def two: tostring | if length < 2 then "0" + . else . end;
    def time_label:
        floor as $s | ($s / 60 | floor | two) + ":" + ($s % 60 | two);
    def number:
        if test("^[0-9]{1,18}([.,][0-9]+)?$") then sub(","; ".") | tonumber else null end;
    def spaces($count): " " * ([0, $count] | max) // "";

    24 as $width
    | "foreground=\"#a6adc8\"" as $secondary
    | "foreground=\"#7f849c\"" as $muted
    | "<span size=\"4pt\"> </span>" as $gap
    | ($metadata | split("\u001f") | if length == 4 then . else ["", "", "", ""] end)
        as [$raw_title, $raw_artist, $raw_album, $length_us]
    | ($raw_title | clean) as $title
    | ($raw_artist | clean) as $artist
    | ($raw_album | clean) as $album
    | ($player | player_label | clean | shorten(15)) as $name
    | (if $status == "Playing" then "Playing"
       elif $status == "Paused" then "Paused"
       elif $status == "Stopped" then "Stopped"
       else "" end) as $state
    | (($name | escape | span($secondary)) +
        if $state == "" then "" else
            spaces($width - ($name | length) - ($state | length)) +
            ($state | span(if . == "Playing" then "foreground=\"#a6e3a1\"" else $muted end))
        end) as $header
    | [if $title != "" then ($title | shorten(40) | escape | span("size=\"125%\" weight=\"bold\"")) else empty end,
       if $artist != "" and $artist != $title then ($artist | shorten(44) | escape | span($secondary)) else empty end,
       if $album != "" and $album != $title and $album != $artist then
           ($album | shorten(44) | escape | span($muted + " size=\"90%\"")) else empty end] as $track
    | ($length_us | number | if . != null and . > 0 then . / 1000000 else null end) as $duration
    | ($position | number) as $elapsed
    | (if $duration != null and $elapsed != null then
           ([$elapsed, $duration] | min) as $clamped
           | ($width * $clamped / $duration | round) as $filled
           | ($clamped | time_label) as $left
           | ($duration | time_label) as $right
           | [(if $filled > 0 then "━" * $filled | span("foreground=\"#89b4fa\"") else "" end) +
              (if $filled < $width then "━" * ($width - $filled) | span("foreground=\"#45475a\"") else "" end),
              (($left + spaces($width - ($left | length) - ($right | length)) + $right) | span($secondary))]
       else [] end) as $progress
    | {text: ($icon + " " + (if $artist == "" then "" else $artist + " - " end) +
              (if $title == "" then "Unknown title" else $title end) | escape),
       class: $class,
       tooltip: ([$header] + (if $track == [] then [] else [$gap] + $track end) +
                 (if $progress == [] then [] else [$gap] + $progress end) | join("\n"))}'
