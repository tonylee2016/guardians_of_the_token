# Records e2e/demo.sh to e2e-report/demo.gif and demo.mp4 with VHS
# (https://github.com/charmbracelet/vhs). CI runs it after the e2e tests;
# locally: `vhs e2e/demo.tape` with GOT installed on PATH.
Output e2e-report/demo.gif
Output e2e-report/demo.mp4

Set Shell "bash"
Set FontSize 15
Set Width 1400
Set Height 900
Set Padding 20
Set TypingSpeed 25ms
Set Theme "Catppuccin Mocha"

Hide
Type "export PS1='$ ' DEMO_PAUSE=2 && clear"
Enter
Show

Type "bash e2e/demo.sh"
Sleep 500ms
Enter
# The demo prints "All guards checked." when it finishes.
Wait+Screen@180s /All guards checked/
Sleep 3s
