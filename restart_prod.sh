#!/usr/bin/env bash

exec systemctl --user restart \
  closing-bet-backend.service \
  closing-bet-frontend.service
