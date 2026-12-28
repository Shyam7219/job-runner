#!/bin/bash
# Decrypt the private bundle (profile, resumes) into the checkout. Needs STATE_KEY.
set -e
openssl enc -d -aes-256-cbc -pbkdf2 -iter 200000 -pass env:STATE_KEY -in private.tar.gz.enc | tar -xz
echo "private files unlocked"
