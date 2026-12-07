#!/bin/bash
# render.sh board.kicad_pcb out.png [layers]
L=${3:-F.Cu,F.SilkS,Edge.Cuts,F.Fab}
kicad-cli pcb export svg --exclude-drawing-sheet --page-size-mode 2 -l $L "$1" -o /tmp/r.svg >/dev/null && python3 -c "import cairosvg,sys; cairosvg.svg2png(url='/tmp/r.svg', write_to='$2', output_width=1600, background_color='white')"
