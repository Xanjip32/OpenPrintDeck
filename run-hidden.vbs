' Starts OpenPrintDeck with no console window. Logs go to dashboard.log next to this file.
' Watchdog: whenever the server exits (crash, killed, window closed) it is started again.
' stop.bat ends this loop before it stops the server.
Set fso = CreateObject("Scripting.FileSystemObject")
dir = fso.GetParentFolderName(WScript.ScriptFullName)
Set sh = CreateObject("WScript.Shell")
sh.CurrentDirectory = dir
args = ""
If WScript.Arguments.Count > 0 Then
  If WScript.Arguments(0) = "--open-setup" Then args = " --open-setup"
End If
script = " """ & dir & "\run.py"""
pythonw = dir & "\runtime\pythonw.exe"
If fso.FileExists(pythonw) Then
  cmds = Array("""" & pythonw & """")
Else
  cmds = Array("pyw -3", "pythonw")
End If
On Error Resume Next
Do
  For Each c In cmds
    Err.Clear
    sh.Run c & script & args, 0, True
    If Err.Number = 0 Then Exit For
  Next
  args = ""  ' open the setup page only on the first start
  WScript.Sleep 10000
Loop
