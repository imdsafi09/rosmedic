#!/bin/bash
# The installed command as a user runs it: break a workspace, fix, history, undo.  Needs root and lab_repair.sh once before.
if [ -z "${INSIDE:-}" ]; then
  bash "$(dirname "$0")/../packaging/build_deb.sh" /tmp/rm_deb >/dev/null
  rm -rf /tmp/rm_root; dpkg-deb -x /tmp/rm_deb/rosmedic_*.deb /tmp/rm_root
  rm -rf /root/rosmedic_lab/copy_e2e; cp -a /root/rosmedic_lab/base /root/rosmedic_lab/copy_e2e
  INSIDE=1 exec unshare -m --propagation private bash -c 'mount --bind /root/rosmedic_lab/copy_e2e /root/rosmedic_lab/ws; exec bash "$0"' "$0"
fi
export PYTHONPATH=/tmp/rm_root/usr/lib/python3/dist-packages ROS_DOMAIN_ID=88 ROS_AUTOMATIC_DISCOVERY_RANGE=LOCALHOST
M="python3 -m rosmedic"; cd /root/rosmedic_lab/ws; Y=src/robo_bringup/config/base.yaml
sed -i 's/publish_rate: 20.0/publish_rate: 20/' $Y; cp $Y /tmp/broken.yaml
. /opt/ros/lyrical/setup.bash; colcon build --packages-select robo_bringup >/dev/null 2>&1
L="ros2 launch robo_bringup bringup.launch.py"
$M run --quiet --for 5 -- $L > /tmp/e1; echo "run: exit $? (want 1)"
$M fix --dry-run --for 5 -- $L > /dev/null 2>&1; echo "dry run: exit $? (want 1)"; cmp $Y /tmp/broken.yaml && echo "dry run changed nothing"
$M fix --for 5 -- $L < /dev/null 2>&1 | tail -1; 
$M fix -y --for 6 -f json --html /tmp/e2e.html -- $L > /tmp/e3.json 2> /tmp/e3.err; echo "fix: exit $? (want 0)"; tail -22 /tmp/e3.err
python3 -c "import json; d=json.load(open('/tmp/e3.json')); print('json ok, healthy', d['healthy'], [s['outcome'] for s in d['steps']])"
$M history; $M undo; echo "undo: exit $?"; cmp $Y /tmp/broken.yaml && echo "file is back to the byte"; $M undo; echo "second undo: exit $? (want 2)"
cp /tmp/e2e.html /mnt/e/rosmedic/tests/out_fix.html
pgrep -af "[r]obo_base/lib|[l]aunch.py" || echo "nothing left running"
