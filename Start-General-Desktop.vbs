Option Explicit

Dim files, root, python, shell
Set files = CreateObject("Scripting.FileSystemObject")
root = files.GetParentFolderName(WScript.ScriptFullName)
python = files.BuildPath(root, ".venv\Scripts\pythonw.exe")
If Not files.FileExists(python) Then
    MsgBox "Install the repository's Python environment with uv sync first.", vbExclamation, "General"
    WScript.Quit 1
End If

Set shell = CreateObject("WScript.Shell")
shell.CurrentDirectory = root
shell.Run Chr(34) & python & Chr(34) & " -B -m tools.general_desktop", 0, False
