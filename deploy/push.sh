#!/usr/bin/env bash
# From the Mac: ./deploy/push.sh <server-ip> <path-to-ssh-private-key>
# Copies the code (not the local data) to the server and runs install.sh there.
set -euo pipefail
IP=$1; KEY=$2
cd "$(dirname "$0")/.."
chmod 600 "$KEY"
tar --exclude __pycache__ -czf /tmp/grocery-bundle.tgz grocery_checker deploy shopping_list.txt
scp -i "$KEY" -o StrictHostKeyChecking=accept-new /tmp/grocery-bundle.tgz "ubuntu@$IP:/tmp/"
ssh -t -i "$KEY" "ubuntu@$IP" 'rm -rf /tmp/gc && mkdir /tmp/gc && tar -xzf /tmp/grocery-bundle.tgz -C /tmp/gc && sudo bash /tmp/gc/deploy/install.sh'
