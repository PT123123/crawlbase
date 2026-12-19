; human_input.ahk —— 第一档的可选增强：AutoHotkey 版人类化输入
;
; 什么时候用它？
;   当你要操作的目标程序「拒绝 SendInput 的合成事件」但接受 AutoHotkey 的输入时
;   （少数老式银行 U 盾控件、某些游戏反外挂、部分远程桌面客户端）。
;   AHK 与本项目的 Python 层能力等价，但走的是独立实现，可作为交叉兜底。
;
; 怎么用？
;   1. 装 AutoHotkey v2（https://www.autohotkey.com/）
;   2. 运行本脚本：  "C:\Program Files\AutoHotkey\v2\AutoHotkey64.exe" tier1_os_sim\ahk\human_input.ahk
;   3. 脚本会监听一个「指令文件」，Python 侧写指令进去即可驱动：
;        tier1_os_sim\ahk\_cmd.txt     每行一条指令，执行后清空
;        tier1_os_sim\ahk\_result.txt  执行结果（JSON 行）
;
;   之所以用文件而不是 IPC：跨权限级别（UAC）通信最稳的就是文件，不会被 UIPI 拦。
;
; 指令格式（每行一条）：
;   move|x|y|durationMs        人类化曲线移动（三次贝塞尔 + 缓入缓出）
;   click|x|y|button|clicks   移动到落点后点击
;   type|text                 按人类节奏打字
;   key|ctrl+shift+i          组合键
;   scroll|delta              拟人惯性滚动
;   abort                     立即停止后续指令
;
; 急停：随时按 F12。

#Requires AutoHotkey v2.0
#SingleInstance Force
SendMode "Event"          ; Event 模式比 Input 模式更"像真的"，兼容性也更好
SetKeyDelay 30, 45
SetMouseDelay 12

AHK_DIR   := A_ScriptDir
CMD_FILE  := AHK_DIR "\_cmd.txt"
RES_FILE  := AHK_DIR "\_result.txt"
RUNNING   := true

; ---------------- 急停 ----------------
F12:: {
    global RUNNING
    RUNNING := false
    Log('{"ok":true,"event":"abort"}')
}

; ---------------- 人类化鼠标移动 ----------------
; 三次贝塞尔 + 缓入缓出速度剖面，与 Python 侧 humanize.human_path 同构
HumanMove(x1, y1, durMs := 0) {
    MouseGetPos(&x0, &y0)
    dist := Sqrt((x1 - x0) ** 2 + (y1 - y0) ** 2)
    if (dist < 1)
        return
    if (durMs <= 0) {
        ; Fitts 定律：a + b * log2(2D/W)
        durMs := Round((0.10 + 0.115 * Log(2 * dist / 24) / Log(2)) * 1000)
    }
    durMs := Max(durMs, 40)

    ; 控制点做比例偏移，制造弧线
    nx := -(y1 - y0) / (dist ? dist : 1)
    ny := (x1 - x0) / (dist ? dist : 1)
    bow := dist * (0.04 + Random(0, 120) / 1000)
    c1x := x0 + (x1 - x0) * 0.30 + nx * bow
    c1y := y0 + (y1 - y0) * 0.30 + ny * bow
    c2x := x0 + (x1 - x0) * 0.72 - nx * bow * 0.6
    c2y := y0 + (y1 - y0) * 0.72 - ny * bow * 0.6

    steps := Max(8, Min(160, Round(dist / 3.2)))
    stepMs := durMs // steps
    Loop steps {
        t := A_Index / steps
        e := 0.5 * (1 - Cos(3.14159265 * t))     ; ease-in-out
        u := 1 - e
        px := u ** 3 * x0 + 3 * u ** 2 * e * c1x + 3 * u * e ** 2 * c2x + e ** 3 * x1
        py := u ** 3 * y0 + 3 * u ** 2 * e * c1y + 3 * u * e ** 2 * c2y + e ** 3 * y1
        ; 手抖
        px += Random(-8, 8) / 10
        py += Random(-8, 8) / 10
        MouseMove(Round(px), Round(py), 0)
        Sleep(stepMs ? stepMs : 1)
        if (!RUNNING)
            return
    }
    MouseMove(x1, y1, 0)
}

; ---------------- 指令处理 ----------------
HandleLine(line) {
    global RUNNING
    if (line = "")
        return
    parts := StrSplit(line, "|")
    cmd := Trim(parts[1])

    switch cmd {
        case "move":
            HumanMove(Integer(parts[2]), Integer(parts[3]), parts.Has(4) ? Integer(parts[4]) : 0)
        case "click":
            HumanMove(Integer(parts[2]), Integer(parts[3]))
            Sleep(Random(90, 260))                 ; 落点停顿
            Click((parts.Has(4) ? parts[4] : "Left"), (parts.Has(5) ? Integer(parts[5]) : 1))
        case "type":
            ; 逐字符 + 随机间隔，模拟真实按键节奏
            Loop Parse parts[2] {
                if (!RUNNING)
                    return
                SendText(A_LoopField)
                Sleep(Random(35, 130))
                if (Mod(A_Index, 7) = 0)
                    Sleep(Random(60, 260))
            }
        case "key":
            for k in StrSplit(parts[2], "+")
                Send("{" Trim(k) " down}")
            Sleep(Random(25, 70))
            keys := StrSplit(parts[2], "+")
            Loop keys.Length
                Send("{" Trim(keys[keys.Length - A_Index + 1]) " up}")
        case "scroll":
            d := Integer(parts[2])
            n := Random(2, 4)
            Loop n {
                Send("{" (d > 0 ? "WheelUp" : "WheelDown") " " Random(1, 3) "}")
                Sleep(Random(30, 100))
            }
        case "abort":
            RUNNING := false
        default:
            Log('{"ok":false,"error":"unknown command: ' cmd '"}')
            return
    }
    Log('{"ok":true,"cmd":"' cmd '"}')
}

Log(json) {
    FileAppend(json "`n", RES_FILE, "UTF-8")
}

; ---------------- 主循环：轮询指令文件 ----------------
; 用轮询而不是 ReadDirectoryChangesW：简单、稳、不会漏事件
Log('{"ok":true,"event":"ready","mode":"poll"}')
SetTimer(Poll, 120)

Poll() {
    global RUNNING
    if (!RUNNING)
        return
    if (!FileExist(CMD_FILE))
        return
    try {
        content := FileRead(CMD_FILE, "UTF-8")
    } catch {
        return
    }
    ; 先清空再执行，避免重复执行；FileDelete + 立即重建，防止写方拿到不存在的路径
    try FileDelete(CMD_FILE)
    catch {
    }
    FileAppend("", CMD_FILE, "UTF-8")
    for line in StrSplit(content, "`n", "`r") {
        if (Trim(line) != "")
            HandleLine(Trim(line))
        if (!RUNNING)
            return
    }
}
