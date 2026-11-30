-- AI小镇.app 的界面层，由 town/launcher/build_app.sh 编译成一个常驻程序坞的小程序。
-- 点图标：确保小镇服务器在跑，用默认浏览器打开小镇；再点一次（或点程序坞里的图标）：再打开一次页面。
-- 从程序坞退出：停掉它自己起的服务器。别处起的服务器（比如终端里的 python3 town/server.py）只打开页面，不碰它。
-- 真正的活都在 Contents/Resources/town-launcher → town/launcher/launcher.py 里。

global serverPid

on run
	set serverPid to 0
	if not my ensureTown() then
		quit
	else if serverPid is 0 then
		quit
	end if
end run

on reopen
	-- 这次没打开也不退出：自己的服务器可能还好好的；它真停了的话，空闲检查会发现
	if my ensureTown() then
		if serverPid is 0 then quit
	end if
end reopen

on idle
	if serverPid is not 0 then
		try
			set reply to do shell script my launcherCmd("status")
		on error
			set reply to "down"
		end try
		if not (reply starts with "ours") then
			set serverPid to 0
			activate
			set choice to button returned of (display dialog "小镇服务器停了。" buttons {"看日志", "退出", "重新启动"} default button "重新启动" with title "AI小镇" with icon caution giving up after 60)
			if choice is "重新启动" then
				if not my ensureTown() then quit
			else -- 一分钟没人回答（比如正在注销）就当作退出
				if choice is "看日志" then my openLog()
				quit
			end if
		end if
	end if
	return 20
end idle

on quit
	if serverPid is not 0 then
		try
			do shell script my launcherCmd("stop")
		end try
		set serverPid to 0
	end if
	continue quit
end quit

-- 启动（或确认）服务器并打开页面；失败时弹窗说明原因，返回 false
on ensureTown()
	try
		set reply to do shell script my launcherCmd("start")
	on error errMsg
		activate
		set choice to button returned of (display dialog "小镇没能启动：" & return & return & errMsg buttons {"看日志", "好"} default button "好" with title "AI小镇" with icon stop giving up after 120)
		if choice is "看日志" then my openLog()
		return false
	end try
	set oldDelims to AppleScript's text item delimiters
	set AppleScript's text item delimiters to " "
	set parts to text items of reply
	set AppleScript's text item delimiters to oldDelims
	if (count of parts) < 3 then
		activate
		display dialog "启动器的回答看不懂：" & reply buttons {"好"} default button "好" with title "AI小镇" with icon stop giving up after 60
		return false
	end if
	if item 1 of parts is "ours" then
		set serverPid to (item 2 of parts) as integer
	else
		set serverPid to 0
	end if
	do shell script "open " & quoted form of (item 3 of parts)
	return true
end ensureTown

on launcherCmd(action)
	return quoted form of (POSIX path of (path to me) & "Contents/Resources/town-launcher") & " " & action
end launcherCmd

on openLog()
	try
		do shell script my launcherCmd("log")
	on error errMsg
		display dialog errMsg buttons {"好"} default button "好" with title "AI小镇" giving up after 30
	end try
end openLog
