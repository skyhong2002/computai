# One-line display / 一行顯示

`computai --line` prints one line such as

    Claude week 58% left ! May run out in 2d0h｜Codex week 0% left (1d0h)｜API value today $6.90

- **Claude / Codex**: the most urgent limit window of each subscription, which is not always the most used one.
  Order: used up, then forecast to run out before it resets (earliest first), then the highest use.
  A reading older than 6 hours comes last and shows its age. A window whose reset time has passed counts as 0%.
- The percentage is what is **left**; `[general] limits = used` shows what is used instead. At 90% used or more,
  the time until the reset is shown in brackets, unless a forecast or the age of the reading is shown instead.
- **API value today**: the API-equivalent cost of everything recorded today (local time).
- `--sep " | "` changes the separator, `--json` gives the same data as JSON.
- `--line` re-reads the logs at most every 30 seconds, so it is cheap to call often.
- If the output encoding cannot write Chinese, the text is English so that "left" and "used" stay readable.

### If a script reads this output

`0.1.0-beta.1` picked the window with the highest `used_percent`. Now the most urgent window is picked, so
**`used_percent` can go down, and `window` can change, with the same data**:

| Same ledger | beta.1 | Now |
|---|---|---|
| `limits[0].window` | `5h` | `week` (forecast to run out before its reset) |
| `limits[0].used_percent` | `45.0` | `42.0` |
| `limits[0].eta_full` | not present | `174000` (seconds) |

- `used_percent` is still the used share of the window named in `window`, whatever `[general] limits` says.
- Alerts of the form "`used_percent` above N" can miss a fuller window that is not the most urgent one. Read
  `limits` from `computai --summary --json`, which lists every window, when you need the maximum.
- `eta_full` appears only for windows forecast to run out early, `age` only for old readings.
- The text form also changed: it adds the window name and the forecast or age, and ends with `API value today $8.59`
  where beta.1 wrote `today $8.6`. The percentage was already what is left.

Codex limits come from the Codex session logs. Claude limits only exist in the JSON that Claude Code
passes to its status line, so they appear once `computai --statusline` has run at least once
(Claude Pro/Max accounts only).

## Claude Code status line

`~/.claude/settings.json`:

```json
{
  "statusLine": {
    "type": "command",
    "command": "computai --statusline"
  }
}
```

`--statusline` reads `rate_limits.five_hour` and `rate_limits.seven_day` from stdin, stores them in the
ledger, and prints the same line as `--line`. It ignores every other field in the payload.

If you already have a status line script, keep it and feed the same input to ComputAI:

```sh
#!/bin/sh
input=$(cat)
mine=$(printf '%s' "$input" | your-existing-statusline)
printf '%s  %s\n' "$mine" "$(printf '%s' "$input" | computai --statusline)"
```

## tmux

```tmux
set -g status-interval 60
set -g status-right '#(computai --line --sep " · ")'
```

## SwiftBar / xbar (macOS menu bar)

Copy [`contrib/swiftbar/computai.2m.sh`](../contrib/swiftbar/computai.2m.sh) into your SwiftBar plugin
folder and make it executable. The menu bar shows the line; the drop-down shows this month's summary.

---

## 中文說明

`computai --line` 輸出一行：每個訂閱最急迫的額度週期還剩多少，加上今天的 API 等值。最急迫的不一定是用量最高的，
順序是已用完、預計在重置前用完（最早的在前）、用量最高；超過 6 小時的舊讀數排最後，並標出多久以前。
百分比預設是**剩下**，`[general] limits = used` 改為已用。已用 90% 以上會附重置倒數；有耗盡預測或讀數過舊時，改寫預測或多久以前。
輸出編碼寫不出中文時改用英文，避免看不出是剩下還是已用。

**用程式讀取時請注意**：`0.1.0-beta.1` 選的是 `used_percent` 最高的週期，現在選最急迫的。**同一份資料的
`used_percent` 可能變小，`window` 也可能不同**，例如從 `5h` 的 45.0 變成 `week` 的 42.0。`used_percent` 一律是
`window` 那個週期的已用比例。用「`used_percent` 超過 N」當警報的腳本，可能漏掉用量更高但沒那麼急的週期；需要最大值時，
請改讀 `computai --summary --json` 的 `limits`，那裡列出所有週期。`eta_full` 只在預計提早用完時出現，`age` 只在讀數過舊時出現。
Codex 的額度從 log 讀；Claude 的額度只有 Claude Code 傳給 statusline 的 JSON 裡有，所以要把
`computai --statusline` 設成 Claude Code 的 statusLine 指令（設定方式見上面），跑過一次之後
`--line`、tmux、SwiftBar 才看得到 Claude 的百分比（限 Pro/Max 帳號）。
`--statusline` 只讀 `rate_limits`，其他欄位一概不看。
