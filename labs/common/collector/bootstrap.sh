#!/usr/bin/env bash
set -euo pipefail
umask 077
cd /opt/range/collector
export AWS_DEFAULT_REGION
AWS_DEFAULT_REGION=$(jq -r .region settings.json)
bucket=$(jq -r .bucket settings.json)
secret_parameter=$(jq -r .secret_parameter settings.json)
data_volume=$(jq -r .data_volume settings.json)
collector_ip=$(jq -r .collector_ip settings.json)
volume_serial=${data_volume//-/}

stage=prepare-storage
fail_report() {
  # Report only controlled stage names and exit codes, never expanded commands
  # (those can contain credentials). Keep the full log on the instance.
  printf '{"status":"failed","stage":"%s","exit_code":%s,"line":%s,"log_path":"/var/log/cloud-init-output.log"}' "$stage" "$1" "$2" > /tmp/range-collector-status.json
  aws s3 cp /tmp/range-collector-status.json "s3://$bucket/status/collector.json" --only-show-errors || true
}
trap 'fail_report "$?" "$LINENO"' ERR

# S3 bootstrap uses umask 077. Container processes run as UID 1000 and
# need read access to non-secret mounted configuration, but not .env/settings.
chmod 755 pipeline
chmod 644 logstash.yml pipeline/*.conf pipeline/*.rb

for attempt in $(seq 1 120); do
  data_device=$(lsblk -dn -o PATH,SERIAL | awk -v wanted="$volume_serial" '$2 == wanted {print $1}')
  if [ -n "$data_device" ]; then break; fi
  sleep 5
done
test -n "$data_device"
if ! blkid "$data_device" >/dev/null 2>&1; then mkfs.ext4 "$data_device"; fi
mkdir -p /srv/range
volume_uuid=$(blkid -s UUID -o value "$data_device")
if ! grep -q "$volume_uuid" /etc/fstab; then printf 'UUID=%s /srv/range ext4 defaults,nofail 0 2\n' "$volume_uuid" >> /etc/fstab; fi
mountpoint -q /srv/range || mount /srv/range
mkdir -p /srv/range/elasticsearch /srv/range/logstash
chown -R 1000:0 /srv/range/elasticsearch /srv/range/logstash
chmod 750 /srv/range/elasticsearch /srv/range/logstash
printf 'vm.max_map_count=1048576\n' > /etc/sysctl.d/90-range-elasticsearch.conf
sysctl -w vm.max_map_count=1048576

# Pin Compose and verify its official release checksum before installation.
stage=install-docker-compose
compose_version=v2.40.3
mkdir -p /usr/local/lib/docker/cli-plugins
curl -fsSL "https://github.com/docker/compose/releases/download/$compose_version/docker-compose-linux-x86_64" -o /tmp/docker-compose-linux-x86_64
curl -fsSL "https://github.com/docker/compose/releases/download/$compose_version/checksums.txt" -o /tmp/range-compose-checksums
(cd /tmp && awk '$2 == "docker-compose-linux-x86_64" || $2 == "*docker-compose-linux-x86_64"' range-compose-checksums | sha256sum -c -)
install -m 755 /tmp/docker-compose-linux-x86_64 /usr/local/lib/docker/cli-plugins/docker-compose

stage=load-credentials
aws ssm get-parameter --name "$secret_parameter" --with-decryption --query Parameter.Value --output text > secrets.json
python3 - <<'PY'
import json, pathlib, secrets
s = json.loads(pathlib.Path('secrets.json').read_text())
settings = json.loads(pathlib.Path('settings.json').read_text())
env = {k.upper():v for k,v in s.items()}
existing = pathlib.Path('.env')
old = dict(line.split('=',1) for line in existing.read_text().splitlines() if '=' in line) if existing.exists() else {}
env['KIBANA_ENCRYPTION_KEY'] = old.get('KIBANA_ENCRYPTION_KEY',secrets.token_hex(32))
env['RANGE_LOGSTASH_WORKERS'] = '4' if settings.get('telemetry_profile') == 'domain' else '2'
existing.write_text('\n'.join(f'{k}={v}' for k,v in env.items())+'\n')
PY
rm secrets.json

stage=configure-tls
token=$(curl -fsS -X PUT -H 'X-aws-ec2-metadata-token-ttl-seconds: 60' http://169.254.169.254/latest/api/token)
public_ip=$(curl -fsS -H "X-aws-ec2-metadata-token: $token" http://169.254.169.254/latest/meta-data/public-ipv4)
mkdir -p certs
if [ ! -f certs/ca.key ]; then
  openssl req -x509 -newkey rsa:3072 -nodes -keyout certs/ca.key -out certs/ca.crt -sha256 -days 365 -subj '/CN=TerraLabs CA' -addext 'basicConstraints=critical,CA:TRUE' -addext 'keyUsage=critical,keyCertSign,cRLSign'
fi
openssl req -newkey rsa:3072 -nodes -keyout certs/server.key -out certs/server.csr -subj '/CN=range-collector'
printf 'subjectAltName=DNS:elasticsearch,DNS:kibana,DNS:localhost,IP:127.0.0.1,IP:%s,IP:%s\nextendedKeyUsage=serverAuth\n' "$collector_ip" "$public_ip" > certs/server.ext
openssl x509 -req -in certs/server.csr -CA certs/ca.crt -CAkey certs/ca.key -CAcreateserial -out certs/server.crt -days 365 -sha256 -extfile certs/server.ext
openssl pkcs8 -topk8 -nocrypt -in certs/server.key -out certs/server.pkcs8.key
chmod 755 certs
chown 1000:0 certs/server.key certs/server.pkcs8.key
chmod 600 certs/server.key certs/server.pkcs8.key certs/ca.key
chmod 644 certs/ca.crt certs/server.crt
aws s3 cp certs/ca.crt "s3://$bucket/public/ca.crt" --only-show-errors

stage=start-elasticsearch
docker compose up -d elasticsearch
stage=configure-elasticsearch
for attempt in $(seq 1 120); do
  if python3 configure-elastic.py; then break; fi
  sleep 5
done
# One final non-retried invocation makes initialization failure fatal.
python3 configure-elastic.py
stage=start-kibana-logstash
docker compose up -d
stage=configure-kibana
for attempt in $(seq 1 120); do
  if python3 configure-kibana.py; then break; fi
  sleep 5
done
python3 configure-kibana.py
stage=install-health-service
cat > /etc/systemd/system/range-telemetry.service <<'UNIT'
[Unit]
Description=TerraLabs telemetry stack
Requires=docker.service
After=docker.service network-online.target
RequiresMountsFor=/srv/range
[Service]
Type=oneshot
RemainAfterExit=yes
WorkingDirectory=/opt/range/collector
ExecStart=/usr/bin/docker compose up -d
ExecStop=/usr/bin/docker compose stop
[Install]
WantedBy=multi-user.target
UNIT
cat > /etc/systemd/system/range-health.service <<'UNIT'
[Unit]
Description=Publish TerraLabs telemetry evidence
After=range-telemetry.service
[Service]
Type=oneshot
WorkingDirectory=/opt/range/collector
ExecStart=/usr/bin/python3 /opt/range/collector/health.py
UNIT
cat > /etc/systemd/system/range-health.timer <<'UNIT'
[Unit]
Description=Check TerraLabs telemetry every minute
[Timer]
OnBootSec=60
OnUnitActiveSec=60
[Install]
WantedBy=timers.target
UNIT
systemctl daemon-reload
systemctl enable range-telemetry.service
systemctl enable --now range-health.timer
python3 health.py
