# Gradient Studio (prototype v0.1)

Files
- GRD.blend            scene + embedded add-on (text block gradient_studio.py, auto-registers on load)
- gradient_studio.py   same add-on as a file (optional: Edit > Preferences > Add-ons > Install from Disk)
- renders/             output (relative paths), renders/tests = prototype test frames

Open on another machine
1. Same Blender version (5.2 LTS). Copy the whole folder.
2. Open GRD.blend and click "Allow Execution" when Blender asks about scripts
   (or enable Preferences > Save & Load > Auto Run Python Scripts).
3. 3D viewport > N > "Gradient Studio" tab.
4. Render panel: Machine = Auto-detect should report RTX on an NVIDIA card. Pick Quality = Final,
   choose Format, then Still / Animation. Output goes to renders/<format>/frame_####.png (16-bit).

Notes
- Everything loops over "Loop length"; frame count = loop length x frame rate.
- Engine: Cycles is the reference. EEVEE is the fast option on the RTX machine.
  On the M1 Mac (macOS 13.5) EEVEE fails to compile its shaders and stalls Blender: keep Cycles there.
- Mac profile renders on CPU on purpose: the Metal GPU path stalls for minutes when a new
  material feature is first used. "Mac (Metal GPU)" is available if you want to try it.
- "Rebuild" recreates all node trees from the add-on code and keeps your settings.
