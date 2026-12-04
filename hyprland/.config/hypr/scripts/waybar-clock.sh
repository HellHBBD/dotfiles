#!/usr/bin/env bash
set -u

read -r day time year month today week weekday < <(date '+%m/%d %H:%M %Y %-m %-d %V %A')
text="$day $time"
calendar=$(cal --monday --color=never "$month" "$year" | awk -v today="$today" '
    NR == 2 {
        for (i = 1; i <= NF; i++) {
            printf "%s<span foreground=\"%s\">%s</span>", (i == 1 ? "" : "  "), \
                (i <= 5 ? "#a6adc8" : "#f38ba8"), $i
        }
        printf "\n"
    }
    NR > 2 && /[0-9]/ {
        # cal supplies three-character cells; retain the empty cells and
        # widen the gaps without changing the two-digit cell width.
        for (i = 1; i <= 7; i++) {
            cell = substr($0, 3 * i - 2, 2)
            if (i > 1) printf "  "
            if (cell !~ /[0-9]/) {
                printf "  "
                continue
            }
            date = cell + 0
            # A thin space (3 px) and a quarter-em space (4 px) split one
            # digit of padding across both sides at the grid font size.
            label = (date < 10 ? "&#x2009;" date "&#x2005;" : date)
            if (date == today) {
                printf "<span foreground=\"#1e1e2e\" background=\"#89b4fa\" weight=\"bold\">%s</span>", label
            } else if (i >= 6) {
                printf "<span foreground=\"#f38ba8\">%s</span>", label
            } else {
                printf "%s", label
            }
        }
        printf "\n"
    }
')

if command -v jq >/dev/null 2>&1; then
    jq -cn --arg text "$text" --arg year "$year" --arg month "$month" \
        --arg grid "$calendar" --arg weekday "$weekday" --arg week "$week" '
        def escape: gsub("&"; "&amp;") | gsub("<"; "&lt;") | gsub(">"; "&gt;");
        def cells: [scan(".") | if test("\\p{Han}") then 2 else 1 end] | add // 0;
        def spaces($n): " " * ([$n, 0] | max) // "";

        # Measured Noto Mono advances: 7 px per grid cell, 8 px per
        # heading cell, and 1 px per spacer glyph at 1.5 pt (96 DPI).
        26 as $width
        | "\($year) 年 \($month) 月" as $heading
        | "<span size=\"1.5pt\">\(spaces(($width * 7 - ($heading | cells) * 8) / 2))</span>" as $inset
        | "\($inset)<span size=\"12pt\" weight=\"bold\">\($heading)</span>\($inset)" as $header
        | "<span foreground=\"#45475a\" line_height=\"0.65\">\("─" * ($width / 2))</span>" as $rule
        | "第 \($week | tonumber) 週" as $iso
        | "<span foreground=\"#a6adc8\">\($weekday | escape)\(spaces($width - ($weekday | cells) - ($iso | cells)))\($iso)</span>" as $footer
        | {text: $text, tooltip: "<span font_family=\"Noto Sans Mono CJK TC, monospace\" size=\"10.5pt\">\([$header, $rule, $grid, $rule, $footer] | join("\n"))</span>"}'
else
    printf '{"text":"%s","tooltip":"%s"}\n' "$text" "$text"
fi
