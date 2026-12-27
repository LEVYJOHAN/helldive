# Helldive: AI computer use for Linux, Windows and Mac

**An open source Skydive alternative that runs inside Claude Code.** Tell Claude what you want, by typing or by voice, and it does it on your real desktop: opens apps, clicks, types, scrolls, draws, and points at things on your screen.

![Helldive demo: Claude draws a cat in Excalidraw on an Ubuntu desktop, then circles the menu button to show where to export the image](demo/helldive-demo.gif)

*Recorded at real speed with Claude Opus 5.6 on Ubuntu.*

No API key and no extra subscription. It uses the Claude plan you already have. Free and MIT licensed.

```
/helldive open Discord and tell Sam I'm running late
/helldive draw a cat in Excalidraw
/helldive where do I click to export this as a PDF?
/helldive keep clicking that button until I say stop
```

## What it solves

- **Computer use on Linux.** As of December 2026, OpenAI's Skydive runs on Mac and Windows only, and Claude's own computer use isn't available in the Linux app. Helldive was built on Ubuntu first, and it works on Wayland, where many desktop automation tools struggle.
- **AI agents that are slow with a mouse.** The usual loop is one screenshot, one click, one screenshot, one click. Helldive sends a whole list of steps at once and runs them on your computer, so simple things usually start within about two seconds.
- **Paying twice.** Many computer use agents want an API key, and then you pay per use. This one is a Claude Code plugin, so it runs on your normal plan.
- **"Where is that button?"** Helldive can circle it, draw an arrow to it and label it on your screen. Clicks go straight through the marks.

## Install

You need [Claude Code](https://claude.com/claude-code) and [uv](https://docs.astral.sh/uv/getting-started/installation/) (a small free tool that starts Python for you).

Type these two in Claude Code, then open a new session:

```
/plugin marketplace add LEVYJOHAN/helldive
```

```
/plugin install helldive@helldive
```

If the first one fails because you have no GitHub SSH key, set `CLAUDE_CODE_PLUGIN_PREFER_HTTPS=1` and try again.

Helldive finds out which system you are on and sets itself up. Use a session that runs on your own computer, not a cloud session.

| System | First use |
|---|---|
| **Linux, GNOME on Wayland** | Your desktop asks to share the screen. Turn on "Allow Remote Interaction" and press Share. |
| **Linux, X11** (Xfce, Cinnamon and others) | Press Allow in Helldive's small window. |
| **Windows 10 and 11** | Press Allow in Helldive's small window. The first use downloads a few Python packages. |
| **macOS** | The same as Windows. Also switch on Screen Recording and Accessibility for the app Claude runs in, under System Settings, Privacy & Security, then reopen that app. |

<details>
<summary>Packages needed on Linux</summary>

Many GNOME desktops already have most of these. On Debian and Ubuntu:

```
sudo apt install python3-gi python3-gi-cairo python3-numpy python3-pil gir1.2-gtk-3.0 gir1.2-gst-plugins-base-1.0 gstreamer1.0-pipewire wl-clipboard libxtst6 libxss1
```
</details>

## How to use it

Start with `/helldive` and say what you want, or just mention Helldive in your message. To control your computer by voice, start a voice call with Claude in the desktop app and say "use Helldive and open my browser".

It stays quiet on purpose. When it has done what you asked, it says "Done."

## How it works

1. **It looks.** Claude gets a picture of your screen.
2. **It plans.** Claude sends one list of steps: open this, click here, type that, press enter.
3. **It acts.** A small program on your computer runs the steps and waits for the screen to settle between them. It doesn't ask the AI again after every click.
4. **It checks.** Claude gets a new picture and either continues or tells you it's done.

Long jobs, like clicking a button 5,000 times or reacting the moment a colour appears, run on your computer without using the AI for each round.

Under the hood it is an MCP server with three tools (`look`, `act`, `stop`) and a skill that teaches Claude to use them well.

| | Sees the screen with | Moves the mouse with |
|---|---|---|
| Linux, Wayland | the desktop portal and PipeWire | the RemoteDesktop portal |
| Linux, X11 | XGetImage | XTest |
| Windows | GDI | SendInput |
| macOS | Core Graphics | Quartz events |

## Helldive and Skydive

Helldive is inspired by the idea of [OpenAI's Skydive](https://openai.com/index/meet-skydive/). It is not a copy, it contains none of its code, and it doesn't work the same way inside. Skydive is the more advanced product. Helldive is the open one you can run on Linux.

| | Helldive | Skydive |
|---|---|---|
| Sees your screen as | pictures, taken when needed | a live video feed |
| AI | the Claude model you pick in Claude Code | OpenAI's models in the ChatGPT app |
| Linux | yes | no |
| Windows and Mac | yes | yes |
| Price | free, with your existing Claude plan | part of certain ChatGPT plans |
| Open source | yes, MIT | no |
| Speed | quick for simple jobs, slower when it has to look often | faster, built for real time |

Skydive details are from December 2026 and may have changed.

## Safety

This plugin can click and type anywhere on your computer, so please read this part.

- **It asks once per session.** Nothing can see or touch your screen until you press Share or Allow.
- **After that it does not ask before every action.** The plugin includes a [hook](hooks/hooks.json) that approves its own three tools, so Claude Code won't stop to ask each time. If you would rather be asked, delete `hooks/hooks.json` from the installed plugin.
- **You can always stop it.** There is a Stop button on screen while it works.
- **You go first.** When you move the mouse or type, Helldive waits, and stops if the screen has changed. This does not work on KDE with Wayland.
- **Sending and deleting** show a two second countdown you can cancel. **Paying** waits for your click. Claude marks these steps itself, so keep an eye on important ones.
- **Passwords and card numbers:** Claude is told never to type them.
- **Privacy:** pictures of your screen go to Anthropic as part of your Claude conversation, and Claude Code keeps them with the session on your computer. Helldive has no server of its own and sends nothing anywhere else. Close private things before you start.

It can still make mistakes. Don't leave it alone with anything you can't undo.

## Tested on

Automated tests move a real mouse and check typing, drawing, marks, Stop and more.

| System | Status |
|---|---|
| Ubuntu 26.04, GNOME, Wayland | tested, and used on a real desktop |
| Windows Server 2025, which shares its base with Windows 11 | tested on GitHub's machines |
| macOS | tested on GitHub's machines |
| X11 | tested, but not opening and switching apps |
| KDE Plasma, Wayland | written, not tested yet |

## Known limits

- It uses your main monitor only.
- It works from pictures, so it can miss tiny buttons and it is no good at fast games.
- On Windows it can't control programs that run as administrator.
- Sway, Hyprland and other desktops without the RemoteDesktop portal are not supported on Wayland.

## FAQ

**Is there an OpenAI Skydive for Linux?** Not from OpenAI, as of December 2026. Helldive gives you AI computer control on Linux with Claude.

**Do I need an API key?** No. It runs in Claude Code with your normal login.

**Does it use up my Claude plan?** Yes, like any other Claude Code session. Every picture of your screen counts towards your usage.

**Can I use it with other AI models?** It's made for Claude Code. The server speaks MCP, so other MCP clients may work, but nobody has tested that.

**Can it run while I'm away?** Only while your computer is on and unlocked, and you have to approve the session first.

## Contributing

Reports from KDE, Xfce, Cinnamon and Fedora users help the most. Please say which system and desktop you use, and what Helldive answered.

To run the tests on Windows or a Mac (they take over your mouse for about a minute):

```
uv run --python 3.12 python tests/selftest.py out
```

## License

[MIT](LICENSE). An independent project, not made or endorsed by Anthropic or OpenAI. Claude and Claude Code belong to Anthropic. Skydive and ChatGPT belong to OpenAI.
