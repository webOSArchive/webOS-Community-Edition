#!/bin/sh
# fetch-corpus.sh DIR: download the library corpus corpus.html loads (jsDelivr) and
# copy the test pages beside it. Then put DIR on the device, e.g.
#   novacom -d <nduid> put ... or tar it over, and open corpus.html in the browser.
set -e
D=${1:?usage: fetch-corpus.sh DIR}
mkdir -p "$D"; cd "$D"
J=https://cdn.jsdelivr.net/npm
while read n u; do curl -sfL -o "$n" "$J/$u"; done <<'L'
alpine.js alpinejs@3.14.8/dist/cdn.min.js
axios.js axios@1.7.9/dist/axios.min.js
bootstrap.js bootstrap@5.3.3/dist/js/bootstrap.bundle.min.js
chart.js chart.js@4.4.7/dist/chart.umd.js
d3.js d3@7.9.0/dist/d3.min.js
d3.min.js d3@7.9.0/dist/d3.min.js
dayjs.js dayjs@1.11.13/dayjs.min.js
flatpickr.js flatpickr@4.6.13/dist/flatpickr.min.js
fuse.js fuse.js@7.0.0/dist/fuse.min.js
gsap.js gsap@3.12.5/dist/gsap.min.js
highlight.js @highlightjs/cdn-assets@11.11.1/highlight.min.js
htmx.js htmx.org@2.0.4/dist/htmx.min.js
jquery3.js jquery@3.7.1/dist/jquery.min.js
katex.js katex@0.16.11/dist/katex.min.js
leaflet.js leaflet@1.9.4/dist/leaflet.js
lodash.js lodash@4.17.21/lodash.min.js
luxon.js luxon@3.5.0/build/global/luxon.min.js
marked.js marked@15.0.4/marked.min.js
mithril.js mithril@2.2.2/mithril.min.js
moment.js moment@2.30.1/min/moment.min.js
popper.js @popperjs/core@2.11.8/dist/umd/popper.min.js
preact.js preact@10.25.4/dist/preact.umd.js
prism.js prismjs@1.29.0/prism.min.js
react.js react@18.3.1/umd/react.production.min.js
reactdom.js react-dom@18.3.1/umd/react-dom.production.min.js
rxjs.js rxjs@7.8.1/dist/bundles/rxjs.umd.min.js
socketio.js socket.io-client@4.8.1/dist/socket.io.min.js
sortable.js sortablejs@1.15.6/Sortable.min.js
swiper.js swiper@11.2.0/swiper-bundle.min.js
three.js three@0.160.0/build/three.min.js
vue2.js vue@2.7.16/dist/vue.min.js
vue3.js vue@3.5.13/dist/vue.global.prod.js
sweetalert2.js sweetalert2@11.15.10/dist/sweetalert2.all.min.js
mathjs.js mathjs@14.0.1/lib/browser/math.js
tomselect.js tom-select@2.4.1/dist/js/tom-select.complete.min.js
choices.js choices.js@11.0.3/public/assets/scripts/choices.min.js
L
HERE=$(cd "$(dirname "$0")" && pwd)
cp "$HERE/corpus.html" "$HERE/syntax-and-apis.html" .
echo "$(ls *.js | wc -l) libraries in $D"
