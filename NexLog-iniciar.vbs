' Inicia o NexLog em segundo plano (sem janela e sem ícone na barra de tarefas).
Set fso = CreateObject("Scripting.FileSystemObject")
Set sh = CreateObject("WScript.Shell")
pasta = fso.GetParentFolderName(WScript.ScriptFullName)
sh.CurrentDirectory = pasta
cmd = """" & pasta & "\nexlog.py"""
On Error Resume Next
sh.Run "pythonw " & cmd, 0, False
If Err.Number <> 0 Then
  Err.Clear
  sh.Run "pyw " & cmd, 0, False
  If Err.Number <> 0 Then MsgBox "Python não encontrado. Instale o Python 3.9+ marcando 'Add Python to PATH'.", 16, "NexLog"
End If
