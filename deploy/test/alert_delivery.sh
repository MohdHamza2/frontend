#!/bin/sh
# Alerts reach a receiver: Alertmanager with the shipped routing plus a webhook receiver, an alert posted to it, and the
# receiver shows the delivery. This is the last hop; that Prometheus raises the alerts is checked with the running stack
# (DEPLOYMENT.md, Monitoring). Run from the repository root; needs Docker. Leaves nothing behind.
set -eu
ID=ragalert-$$
CFG=deploy/test/.alert-delivery.yml
trap 'docker rm -f $ID-am $ID-catch >/dev/null 2>&1; docker network rm $ID >/dev/null 2>&1; rm -f $CFG' EXIT
docker network create $ID >/dev/null
docker run -d --name $ID-catch --network $ID python:3.11-slim python -u -c '
import http.server
class H(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        print("RECEIVED", self.rfile.read(int(self.headers["content-length"])).decode(), flush=True)
        self.send_response(200); self.end_headers()
http.server.HTTPServer(("", 8080), H).serve_forever()' >/dev/null
# the shipped file with a receiver added the way DEPLOYMENT.md says, and a short wait so the check takes seconds
awk -v url="http://$ID-catch:8080/" '{print} /^  - name: default/{print "    webhook_configs: [{ url: \"" url "\" }]"}' deploy/monitoring/alertmanager.yml | sed 's/group_wait: 30s/group_wait: 1s/' > $CFG
docker create --name $ID-am --network $ID -p 127.0.0.1:59393:9093 prom/alertmanager:v0.28.0 >/dev/null
MSYS_NO_PATHCONV=1 docker cp $CFG $ID-am:/etc/alertmanager/alertmanager.yml
docker start $ID-am >/dev/null
for i in $(seq 1 30); do curl -sf localhost:59393/-/ready >/dev/null && break; sleep 1; done
curl -sf -X POST localhost:59393/api/v2/alerts -H 'Content-Type: application/json' \
  -d '[{"labels":{"alertname":"DeliveryTest","severity":"page"},"annotations":{"summary":"A test alert from deploy/test/alert_delivery.sh"}}]'
for i in $(seq 1 30); do
  if docker logs $ID-catch 2>&1 | grep -q '"alertname":"DeliveryTest"'; then echo "ALERT DELIVERY PASSED: the receiver got the alert after ${i}s"; exit 0; fi
  sleep 1
done
echo "ALERT DELIVERY FAILED: nothing arrived in 30 s"; docker logs --tail 20 $ID-am; exit 1
