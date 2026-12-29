#!/bin/sh
# Creates the user 'rhtest' for 'test_install.sh service'; run as root, on test systems only
# The user has full 'sudo' rights that it can take away from itself, and put back
useradd -m rhtest || exit 1
rules=/etc/sudoers.d
echo "rhtest ALL=(ALL) NOPASSWD: ALL" >$rules/rhtest-all
mv_path=$(command -v mv)
echo "rhtest ALL=(root) NOPASSWD: $mv_path $rules/rhtest-all /root/rhtest-all, $mv_path /root/rhtest-all $rules/rhtest-all" >$rules/rhtest-move
chmod 440 $rules/rhtest-all $rules/rhtest-move
visudo -c
