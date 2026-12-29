# Test traceability

Each safety rule, the automated test that checks it, and the manual gate that proves it on hardware.

Each name was checked against the suite, and its test read. Put `test_` in front of it to run it, for example
`uv run pytest -k test_ticket_is_single_use`. The bold word is the file:

| Short name | File |
| --- | --- |
| **config** | `tests/unit/test_config.py` |
| **matrix** | `tests/unit/test_gatekeeper_matrix.py` |
| **lifecycle** | `tests/unit/test_gatekeeper_lifecycle.py` |
| **driver** | `tests/unit/test_ids_can_driver.py` |
| **link** | `tests/unit/test_can_link.py` |
| **codec** | `tests/unit/test_codec.py` |
| **store** | `tests/unit/test_state_store.py` |
| **mqtt** | `tests/unit/test_mqtt_pub.py` |
| **gx** | `tests/unit/test_victron_gx.py` |
| **ha** | `tests/unit/test_home_assistant.py` |
| **arch** | `tests/unit/test_architecture.py` |
| **web** | `tests/unit/test_web.py`. It runs `tests/web/*.test.mjs` with Node: the suite is in brackets, its tests in quotes |
| **mock** | `tests/unit/test_mock_coach.py` |
| **mockgw** | `tests/unit/test_mock_gateway.py` |
| **cli** | `tests/unit/test_cli.py` |
| **api** | `tests/integration/test_api.py` |
| **main** | `tests/integration/test_main.py` |
| **ws** | `tests/integration/test_ws.py` |
| **webui** | `tests/integration/test_web_ui.py` |
| **devices** | `tests/unit/test_devices.py` |
| **pairing** | `tests/integration/test_pairing.py` |
| **broker** | `tests/integration/test_mqtt_broker.py` |
| **image** | `tests/integration/test_gateway_image.py` |
| **vcan** | `tests/integration/test_vcan.py` |
| **harness** | `tests/hil/test_kvaser_harness.py` |

What these tests do not cover:

- **web** `web_logic` needs Node, and skips without it. CI fails instead. No test opens a browser: the drawing in
  `view.mjs` and `app.mjs` was checked by eye against the mock coach.
- **vcan** tests need Linux with `vcan0`. **broker**, **image** and two of the D-Bus proxy (B16) tests need Docker (`pytest -m docker`). CI runs them all; elsewhere they skip.
- **image** starts the gateway container without a network, so it has no `can0` and no broker.
- Bus-off, overruns and wrong CAN modes are simulated, by a fake controller state, fake error frames and made-up kernel messages. No test here has touched an MCP2515.
- `tests/hil/test_bench.py` (`pytest -m hil`) has never run. It waits for M1B, and for an installed Pi kernel with
  `kvaser_usb`: `6.18.65+rpt-rpi-v8`, on the bench Pi on 2026-12-26, lacks it (see the M1 three-node test).

`Manual only` means software cannot prove the rule. `None` means there is no gate of that kind.

## Commands

| # | Rule | Automated test | Manual gate | Milestone |
| --- | --- | --- | --- | --- |
| C1 | Default deny: an empty or unset allowlist refuses everything | **config** `no_path_means_deny_all`, `shipped_example_allows_nothing`; **matrix** `empty_allowlist_denies_every_node` | M0 section 9 | M0 |
| C2 | Allowlist accepts Class B lighting only; any error stops startup | **config** `every_class_but_lighting_is_rejected`, `one_bad_entry_rejects_the_whole_file`, `malformed_documents_are_rejected`, `missing_file_is_an_error_not_an_empty_list` | None | M0 |
| C3 | Class D is refused even if someone lists it | **config** `every_class_but_lighting_is_rejected`, `a_light_label_on_a_never_writable_or_documented_type_is_rejected`; **matrix** `every_address_action_and_class`, `a_documented_dangerous_type_is_refused_even_when_labelled_a_light` | None | M0 |
| C4 | Only the gatekeeper can create an `AuthorizedCommand` | **lifecycle** `authorized_command_cannot_be_forged_or_borrowed`, `authorized_command_cannot_be_edited` | None | M0 |
| C5 | Redeem is one-use and happens before every frame | **lifecycle** `redeem_is_one_use_even_after_a_failure`; **driver** `one_authorized_command_is_one_frame`; **arch** `the_can_driver_redeems_before_it_sends`; **vcan** `authorized_command_is_one_frame_and_a_motor_swap_is_none` | M5 trace | M0, M5 |
| C6 | An address alone is never enough; full identity must match | **matrix** `any_single_identity_difference_denies`; **lifecycle** `light_moves_to_another_address`; **driver** `light_moved_and_motor_took_its_address`, `nodes_that_differ_only_in_product_instance_are_ambiguous` | M5 trace | M0, M5 |
| C7 | Missing, stale, duplicate or shared-address nodes are refused | **matrix** `ambiguous_nodes_never_transmit`; **lifecycle** `node_vanishes`, `node_goes_stale_between_authorize_and_redeem`, `motor_appears_beside_the_light`; **driver** `nodes_that_differ_only_in_product_instance_are_ambiguous`; **link** `frames_that_waited_in_the_kernel_count_as_old` | None | M0 |
| C8 | Relay and motor look the same on the wire; the motor is refused | **driver** `every_address_and_every_raw_type_on_a_full_bus`, `motor_announcement_waiting_in_the_queue_stops_the_frame`, `frames_that_keep_coming_stop_the_frame`; **lifecycle** `light_becomes_motor_at_the_same_address`; **codec** `light_replaced_by_motor_is_ambiguous_not_silently_swapped` | None | M0 |
| C9 | Ticket valid under 2.0 s, expired at exactly 2.0 s, at redeem too | **lifecycle** `ttl_boundary_at_authorize_and_redeem`, `ttl_counts_from_ticket_issue_not_from_authorize`; **api** `expired_ticket_is_409` | None | M0 |
| C10 | Ticket and UUID are single use. A failed attempt uses up both, unless it was refused before it could be granted (inhibit, nonce, duplicate, rate): then only the ticket | **lifecycle** `ticket_is_single_use`, `failed_authorize_burns_the_ticket_and_the_id`, `duplicate_request_id_is_refused_for_the_life_of_the_process`, `an_id_first_seen_without_a_ticket_still_works_once`, `an_id_refused_before_it_could_be_granted_still_works_once` | None | M0 |
| C11 | A full UUID memory refuses new commands and forgets none. Only requests with an issued ticket that pass the rate limit fill it | **lifecycle** `a_full_request_id_memory_refuses_and_forgets_nothing`, `requests_without_an_issued_ticket_cannot_fill_the_request_id_memory`, `ticketed_requests_fill_the_request_id_memory_no_faster_than_the_rate_limit` | None | M0 |
| C12 | Old boot nonce, connection epoch or inventory epoch is refused | **lifecycle** `reboot_invalidates_the_nonce`, `epochs_in_the_request_must_be_current`, `inventory_epoch_change_voids_the_authorization`, `inventory_change_between_the_two_lookups`; **api** `denials_carry_a_reason_and_never_reach_the_driver` | None | M0 |
| C13 | Rate limit | **lifecycle** `rate_limit`; **api** `rate_limit_is_429` | None | M0 |
| C14 | Starts inhibited; link loss inhibits at once and voids tickets | **lifecycle** `starts_inhibited_until_the_link_is_up`, `link_down_voids_everything_and_nothing_replays`; **driver** `nothing_is_replayed_after_a_link_loss`; **main** `shutdown_inhibits_before_it_stops_the_can_driver` | M1B B4 | M0, M1B |
| C15 | A latched fault survives link-up. Only a restart clears it (there is no reset command) | **lifecycle** `bus_off_latch_survives_reconnect`; **driver** `bus_off_latches_through_reconnects`, `a_bus_off_error_frame_latches_too`; **main** `commands_stop_when_the_can_task_ends` | M1B B7 | M0, M1B |
| C16 | Nothing is replayed after reconnect, restart or reboot | **lifecycle** `link_down_voids_everything_and_nothing_replays`, `reboot_invalidates_the_nonce`; **driver** `nothing_is_replayed_after_a_link_loss`, `failed_send_is_never_retried` | M1B B7, B8 | M0, M1B, M5 |
| C17 | With no transmit-capable driver: 503, nothing queued | **api** `no_transmit_path_is_503_and_nothing_is_queued`; **main** `m0_gateway_listens_and_cannot_transmit` | M0 section 9 | M0 |
| C18 | A command not yet redeemed when its request ends (disconnect, timeout, cancelled handler) is revoked, and the answer or the log says whether it was sent. A transmit job that does not finish latches a fault | **api** `a_command_not_yet_redeemed_when_the_client_leaves_is_never_sent`, `a_command_only_queued_when_the_client_leaves_is_never_sent`, `a_command_redeemed_before_the_client_leaves_is_reported_as_sent`, `a_command_not_yet_redeemed_at_the_timeout_is_never_sent`, `a_transmit_job_that_never_finishes_latches_a_fault`, `a_cancelled_request_revokes_a_command_not_yet_redeemed`, `a_cancelled_request_logs_a_command_it_can_no_longer_stop`, `a_request_cancelled_while_it_settles_does_not_claim_the_command_went`; **lifecycle** `a_revoked_command_is_refused_at_redeem`, `revoke_after_redeem_says_the_command_may_have_gone`, `revoking_one_command_leaves_the_others` | None | M0, M5 |

## CAN

| # | Rule | Automated test | Manual gate | Milestone |
| --- | --- | --- | --- | --- |
| B1 | Listen-only refuses to execute before touching the bus | **driver** `listen_only_is_the_default_and_never_touches_the_bus`; **vcan** `the_gateway_puts_nothing_on_the_bus`, `listen_only_bus_refuses_to_send` | M1B B3 | M0, M1B |
| B2 | can0 never ACKs or transmits | Manual only | M1B B3 | M1B |
| B3 | The CAN driver stops, and does not retry, when the kernel mode is not the configured mode. A mode it could not read is retried, never assumed | **link** `wrong_or_unknown_settings_are_refused`, `damaged_messages_never_look_like_a_safe_link`, `one_failed_read_of_the_link_is_retried`; **driver** `wrong_mode_stops_the_driver_instead_of_retrying`; **main** `permanent_can_failure_is_degraded_but_still_serves` | M1B B4 | M0, M1B |
| B4 | Listen-only survives reboot, power loss and unplugging | Manual only | M1B B4 | M1B |
| B5 | One process owns can0 | **driver** `second_owner_is_refused_before_it_opens_the_bus`; **link** `lock_excludes_and_is_reusable`; **vcan** `lock_excludes_another_process`; **cli** `capture_respects_the_gateways_lock`; **harness** `the_listener_refuses_while_the_gateway_holds_the_lock`, `the_listener_holds_the_lock_while_open_and_releases_it` | M1B B4 | M0, M1B |
| B6 | Bus error or bus-off: inhibit, flush, close, no resend | **driver** `bus_off_latches_through_reconnects`, `failed_send_is_never_retried`, `a_bus_off_error_frame_latches_too` | M1B B7 | M0, M1B |
| B7 | A frame already in the MCP2515 can be recalled | Manual only | M1B B8 | M1B, M5 |
| B8 | Diagnostic, session, PID-write and broadcast frames cannot be encoded | **codec** `every_29_bit_header_shape`, `only_a_single_other_node_is_ever_a_target`, `requests_are_never_transmittable`, `no_11_bit_frame_is_transmittable`; **driver** `forbidden_frame_is_not_sent_and_latches` | None | M0 |
| B9 | The default encoder refuses to encode | **codec** `the_only_shipped_encoder_refuses_everything`; **driver** `the_shipped_encoder_sends_nothing` | None | M0 |
| B10 | Overruns are counted and reported | **driver** `overruns_are_counted`, `unknown_drop_count_keeps_receiving_but_never_transmits` | M1B B6 | M0, M1B |
| B11 | No loss over 100,000 frames | Manual only | M1B B5 | M1B |
| B13 | Transmit mode is refused on every real CAN interface, whatever encoder is fitted | **link** `transmit_is_blocked_on_anything_but_vcan_and_says_why`, `an_encoder_does_not_unblock_a_real_interface`; **config** `transmit_cannot_be_configured` | None | M0 |
| B14 | The host script sets listen-only, 250 kbit/s, `restart-ms 0`, a queue of 1 and no one-shot, and refuses without can0's SPI device, or fails (checked as text only) | **arch** `can0_service_configures_listen_only_or_fails`, `weakened_can0_setup_is_detected`, `nothing_turns_one_shot_on`, `can0_unit_and_udev_rule_name_the_same_device`, `can0_device_drift_is_detected` | M1B B2, B4 | M0, M1B |
| B15 | No other process can send on `can0` | **Not met.** Only listen-only prevents it; see [M5 blockers](ARCHITECTURE.md#m5-blockers) | M1B B3 | M1B, M5 |
| B16 | Home Assistant can call BlueZ on the host's D-Bus and no other service | `tests/integration/test_dbus_proxy.py`: `only_bluez_can_be_called_through_the_filter`, `without_the_filter_the_same_calls_get_through`, `the_unit_names_bluez_and_nothing_else`, `no_container_gets_the_host_bus`. Stand-in services on a private bus, not a Pi | M0 section 4, M2 section 9 | M0, M2 |
| B12 | Upstream frame facts match this coach | None until captures exist | M3 capture | M3 |
| B17 | The mock coach cannot reach a real bus: it shares no namespace with the host, sends only on `vcan`, and publishes on loopback only | **mock** `the_mock_stack_cannot_reach_the_real_one`, `a_way_out_of_the_mock_stack_is_detected`, `the_mock_never_opens_a_bus_that_is_not_virtual`, `no_gateway_code_knows_about_the_mock` | None | M0 |
| B18 | Only the mock's gateway can send, only on a virtual bus, and only to its pretend lights. The real one is unchanged | **mockgw** `it_refuses_a_real_interface`, `the_gateways_own_block_holds_too`, `the_mock_gateway_only_swaps_parts_in`, `nothing_but_the_lights_can_be_named`, `a_motor_at_the_lights_address_stops_the_command`, `the_real_gateway_offers_a_listed_light_but_cannot_switch_it`, `the_real_program_builds_the_real_gateway`; **vcan** `the_mock_gateway_switches_a_pretend_light_over_a_real_socket`; **image** `the_image_holds_no_mock` | None | M0 |

## State

| # | Rule | Automated test | Manual gate | Milestone |
| --- | --- | --- | --- | --- |
| S1 | Missing, null or timed-out is `unavailable`, never `0` | **store** `null_is_unavailable_and_zero_is_zero`, `samples_are_refused_while_the_link_is_down`; **gx** `null_and_nonsense_are_unavailable_and_never_zero`; **mqtt** `missing_reading_is_published_as_null_never_zero_or_the_old_value`; **api** `snapshot_shows_absence_as_null_with_a_quality`; **arch** `missing_readings_never_default_to_zero`, `zero_default_in_a_script_is_detected` | M2 section 9 | M0, M2 |
| S2 | Stale after 3 s and unavailable after 10 s, or 3 and 10 missed periods | **store** `fast_field_boundaries`, `slow_field_ages_in_missed_periods` | None | M0 |
| S3 | A stuck background task cannot show old data as valid | **store** `a_snapshot_ages_without_any_background_task` | None | M0 |
| S4 | Combined power only when both legs are valid | **store** `l1_and_l2_age_independently`, `conflict_is_not_usable_as_power` | M4 | M0, M4 |
| S5 | Only the primary or secondary owner can write a value | **store** `unowned_source_is_refused`, `secondary_only_when_primary_is_not_valid` | M4 | M0, M4 |
| S6 | Two valid owners that disagree give `conflict` | **store** `two_valid_owners_that_disagree_conflict`, `a_conflict_names_both_readings_and_nothing_else_does` | M4 | M0, M4 |
| S7 | Restored values start stale | **store** `restored_value_is_never_valid`, `live_replaces_restored_but_not_the_reverse` | None | M0 |
| S8 | Snapshots are atomic; a gap forces a resync | **store** `snapshot_plus_deltas_equals_the_store`, `dropped_history_and_unknown_revisions_are_gaps`; **ws** `slow_client_is_told_to_resync`, `changes_between_every_two_messages_are_neither_lost_nor_repeated` | None | M0 |
| S9 | Safety timing never uses the wall clock | **arch** `safety_modules_never_read_the_wall_clock`; **lifecycle** `wall_clock_jumps_change_nothing`, `monotonic_going_backwards_denies`; **store** `a_clock_that_steps_back_or_breaks_makes_values_unavailable` | None | M0 |

## Interfaces

| # | Rule | Automated test | Manual gate | Milestone |
| --- | --- | --- | --- | --- |
| I1 | The publisher never subscribes to anything | **arch** `source_rule`; **broker** `command_looking_messages_change_nothing` | None | M0 |
| I2 | Never retained, always QoS 0, no `command_topic` in discovery | **mqtt** `everything_is_qos_0_and_not_retained`, `discovery_offers_nothing_to_command`, `the_real_client_is_clean_and_its_will_is_not_retained`; **broker** `home_assistant_sees_telemetry_and_nothing_is_retained` | None | M0 |
| I3 | GX: only the keepalive can be published; `W/` is refused | **gx** `only_the_keepalive_topic_is_allowed`, `a_long_session_publishes_only_keepalives`, `a_portal_id_cannot_widen_the_topics` | M4 | M0, M4 |
| I4 | GX values are unavailable until the full publish completes | **gx** `nothing_is_reported_before_the_full_publish_completes`, `reconnect_starts_from_nothing`, `a_gx_that_stops_completing_is_dropped` | M4 | M0, M4 |
| I5 | An empty, short or placeholder API token stops startup | **config** `missing_or_placeholder_token_is_refused`, `bad_token_file_is_refused`; **main** `process_refuses_to_start_without_a_real_token` | None | M0 |
| I6 | Snapshot, tickets, commands and WebSocket need the token; never in a URL | **api** `every_route_needs_the_token`, `token_is_never_logged`, `only_the_exact_health_path_is_open`; **ws** `token_in_the_url_does_not_count`, `wrong_first_message_gets_nothing` | None | M0 |
| I7 | `/healthz` reveals no secrets | **api** `healthz_is_open_and_shows_only_a_word` | None | M0 |
| I8 | Compose: pinned images, no `--privileged`, no `NET_ADMIN` | **arch** `compose_is_unprivileged_and_pinned`, `bad_compose_is_detected` | None | M0 |
| I9 | The Kvaser harness cannot transmit without the bench flag | **harness** `transmit_needs_the_exact_acknowledgement`, `silent_is_the_default`, `cli_refuses_to_transmit_without_acknowledgement` | M1B | M0, M1B |
| I10 | The shipped broker settings refuse anonymous clients and every command topic | **broker** `shipped_acl_lets_nobody_command`, `anonymous_clients_are_refused` | None | M0 |
| I11 | The shipped container starts locked down, reports its health truthfully and stops cleanly | **image** `the_image_starts_locked_down_and_serves_the_api`, `the_health_check_fails_when_the_api_does_not_answer`, `docker_stop_ends_it_cleanly` | M1B | M0, M1B |
| I12 | Home Assistant can only pass on readings: one topic, listed fields, never retained | **ha** `nonsense_and_unknown_names_are_ignored`, `retained_messages_and_other_topics_are_ignored`, `the_automation_sends_every_field_and_only_readings`; **arch** `the_home_assistant_driver_only_reads_one_topic`, `a_wider_home_assistant_driver_is_detected`; **broker** `readings_go_from_home_assistant_to_the_gateway_and_no_other_way` | M2 | M0, M2 |
| I13 | A frozen or silent Bluetooth source goes stale, then unavailable. OneControl values are vouched for instead, and say so | **ha** `a_frozen_sensor_ages_although_messages_keep_coming`, `silence_from_home_assistant_makes_everything_unavailable`, `shore_ages_by_change_and_onecontrol_sends_no_age`, `a_vouched_value_has_no_age_and_a_measured_one_does` | M2 section 9 for OneControl; M0 section 10e for the Watchdog | M0, M2, M4 |
| I14 | The web UI's files are the only other paths open to read. They are a fixed list, readable only, with strict headers | **api** `every_route_needs_the_token`; **webui** `the_page_and_its_files_need_no_token`, `nothing_else_is_open`, `the_files_are_only_readable`, `every_file_has_the_strict_headers` | None | M0 |
| I15 | The web UI loads nothing from another host, and nothing from the gateway becomes markup | **web** `web_files_stay_local_and_make_no_markup`, `a_bad_web_file_is_detected`; **webui** `every_file_has_the_strict_headers` | None | M0 |
| I16 | The web UI shows nothing as live without a recent, unbroken feed, and never patches over a gap | **web** `web_logic` (protocol) "a gap, a repeat or a surprise is refused and never patched over", "the link is live, then stale after 3 s, then disconnected after 10 s"; (readings) "no reading is valid while the link is not live"; (link) "messages from before a sleep are not taken for news" | None | M0 |
| I17 | In the web UI missing is never 0, half of shore power is never a total, and a conflict is never one value | **web** `web_logic` (readings) "missing is never 0", "the shore total needs both legs valid, now", "a conflict has two readings and no value" | None | M0 |
| I18 | A dead tank sensor raises an exception, also after a reload. What was never available does not. One dead source is one exception | **web** `web_logic` (exceptions) "a dead tank sensor is an exception, also just after a page reload", "what was never available stays calm", "one dead source is one exception, not seven" | M2 | M0, M2 |
| I19 | The web UI offers control of lights only, one attempt for one tap, and calls it confirmed only from telemetry | **web** `web_logic` (commands) "a control exists only for a light that the gateway lists", "each reason to block a control blocks it alone", "a double tap is one request", "only telemetry confirms", "a break between ticket and command sends nothing"; `only_one_module_can_ask_for_a_command` | M5 | M0, M5 |
| I20 | The web UI never puts the token in a URL, and keeps it on the device only if asked, or if the device was paired | **web** `web_logic` (link) "the token goes in the first message and never in the URL", "the token stays on the device only if asked, and clearing takes it everywhere" | None | M0 |
| I21 | Pretend data says so on every screen. Whatever is missing is a fault, unless the owner listed it as not fitted | **web** `only an explicit flag says that the data is pretend, and it follows the gateway`, `what nothing ever mentioned is an exception too, and says what to check`, `equipment that exists but has no reading is missed, unless nothing ever mentioned it`, `a Watchdog that says nothing is an exception, and one that is not fitted has no records`; **ha** `what_is_not_fitted_has_no_record_and_no_source`, `a_mistyped_not_fitted_stops_startup`, `the_template_leaves_out_what_does_not_exist_and_sends_null_for_what_is_offline`; **store** `reported_tells_a_field_nobody_mentions_from_one_that_is_missing` | M2 section 9, M0 section 9 | M0, M2 |
| I22 | A pairing code works once, for two minutes, and is the only way in without a token. A removed device is shut out at once | **devices** `a_code_works_once_even_for_two_at_the_same_moment`, `a_code_expires`, `removal_shuts_out_at_once_and_for_good`, `a_removal_during_a_pairing_is_not_undone`, `a_change_is_stored_although_its_request_was_cancelled`, `a_failed_write_pairs_nothing_but_still_removes`; **pairing** `pairing_needs_a_good_code_and_makes_no_other_path_open`, `a_removed_device_is_shut_out_and_its_screen_disconnected`, `a_request_that_was_still_arriving_at_removal_does_nothing`, `pairing_is_off_unless_it_is_set_up` | None | M0 |
| I23 | Tokens and pairing codes are never stored or logged by the gateway, and a paired device still faces the gatekeeper | **devices** `the_file_holds_no_token_and_no_code`; **pairing** `codes_and_tokens_are_never_logged`, `a_device_gets_past_no_check_of_the_gatekeeper` | None | M0 |
| I24 | The local network sees the screen only over HTTPS, only where it was opened on purpose, and a stolen key is no use for another site | **local_https** `the_proxy_reaches_the_mock_only_and_is_closed_by_default`, `the_proxy_passes_on_to_the_mock_gateway_alone`, `no_other_compose_file_can_open_the_mock`, `a_stolen_key_is_no_use_for_another_site`, `renewing_keeps_what_the_devices_trust`, `the_keys_are_private_and_the_authoritys_is_gone` | Not done: a real iPhone or iPad, and an Android device, refuse a certificate forged for another name | M0 |
| I25 | The gateway never passes on that a slide or awning is in or out, and the Watch list shows a tank in thirds if that is what it reports | **ha** `nothing_can_say_that_a_slide_or_awning_is_in_or_out`; **mock** `the_mock_says_no_more_than_the_coach_can`; **web** `web_logic` (exceptions) "a tank speaks in the steps it knows, and in percent only between them" | M2 section 10: what the entities really send | M2 |

## Outside this software

| # | Rule | Automated test | Manual gate | Milestone |
| --- | --- | --- | --- | --- |
| X1 | All BLE equipment writes are disabled | `scripts/ha_entity_audit.py`, run by hand on the Pi. OneControl only until M4, then the Watchdog too; the rest is listed for review (`test_other_integrations_are_listed_not_passed_silently` in `tests/unit/test_ha_entity_audit.py`). Disabled only through a device or integration counts as enabled (`an_entity_disabled_only_through_its_parent_counts_as_enabled`, `a_disabled_integration_cannot_pass`) | M0 sections 5, 6, 10 | M0, M2, M4 |
| X2 | Integrations match the pinned commit, and OneControl is never below v1.0.60 | Manual only | M0 sections 3, 4, 10b | M0, M4 |
| X3 | The Watchdog's own protection stays on | Manual only | M0 5d and 10b, M2 section 4 | M0, M2, M4 |
| X4 | Rollback works | Manual only | M0 sections 2, 8 | M0 |
| X5 | The Pi's power is within limits, and the converter's faults cannot harm it or the wiring | Manual only | M1 A1 to A6, and A7 before M3; the fuse at the coach's source, in the M3 checklist (not written yet) | M1A, M3 |
| X6 | Correct termination, bench and coach | Manual only | M1B jumper table, M2 section 3 | M1B, M2, M3 |
| X7 | The two CAN channels never join two vehicle domains | Manual only | M1 bench rules | M1B, M3 |
| X8 | The factory panel works without the gateway | Manual only | M0 emergency section | M0 to M5 |
| X9 | Furnace and tank heaters only from the factory panel | Manual only | M0 5c | Every trip |
| X10 | Home Assistant warns when any live shore power value stops reporting, or its age is negative | Manual only (no Home Assistant template test exists). The M4 gate forces a missing value only. A frozen value older than 10 s and a negative age were checked by hand in the pinned image; no gate repeats them | M0 section 10e | M4 |
| X11 | Both BLE integrations stay connected together on the Pi's one adapter | Manual only | M2 section 9, M0 section 10e | M2, M4 |

## Gates not written yet

| Milestone | Must prove | Status |
| --- | --- | --- |
| M3 | Passive capture; upstream frame facts confirmed or corrected | Write from M2 results |
| M4 | Power sources, ownership and freshness on real devices | Write from M2 results |
| M5 | Class B control; stuck-frame recall; session design; Leaf trace of every command | Blocked, see ADR-4 |
| M6 | Measured case for each Phase 2 part | Not started |
