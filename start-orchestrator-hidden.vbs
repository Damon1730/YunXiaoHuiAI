Set sh = CreateObject("WScript.Shell")
' 切到脚本所在目录，隐藏窗口(0)运行 orchestrator，不等待返回(False)
sh.CurrentDirectory = CreateObject("Scripting.FileSystemObject").GetParentFolderName(WScript.ScriptFullName)
sh.Run "cmd /c chcp 65001 >nul & ""C:\Python314\python.exe"" orchestrator.py", 0, False
