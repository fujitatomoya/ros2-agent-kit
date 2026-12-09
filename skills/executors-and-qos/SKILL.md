---
name: executors-and-qos
description: >
  ROS 2 executors, callback groups, and quality of service: which executor to use
  (SingleThreadedExecutor, MultiThreadedExecutor, EventsCBGExecutor) and which ones are deprecated
  or removed per distribution, mutually exclusive versus reentrant callback groups, the deadlock
  from waiting on a service inside a callback, QoS profiles and the reliability and durability
  compatibility rules, and how to diagnose "no messages received". Use whenever the user asks why
  callbacks do not run, why a subscription receives nothing, how to use MultiThreadedExecutor,
  an events executor, or callback groups, or which QoS to pick for sensors, services, or latched
  topics.
---

# Executors and QoS

The executor set changes between distributions, so check the installed rclcpp before naming one:

```bash
ls /opt/ros/$ROS_DISTRO/include/rclcpp/rclcpp/executors/
```

## Executors

| Executor | Use | Where |
| --- | --- | --- |
| `SingleThreadedExecutor` | Default; one callback at a time; `rclcpp::spin(node)` uses it | Every distribution |
| `MultiThreadedExecutor` | Callbacks in parallel, governed by callback groups | Every distribution |
| `EventsCBGExecutor` | Event driven with a thread pool; honors callback groups and uses less CPU than the two above | Jazzy and newer |
| `experimental::executors::EventsExecutor` | Event driven, single-threaded | Jazzy to Lyrical; deprecated on `rolling`, to be removed in the M release |
| `StaticSingleThreadedExecutor` | Do not use | Deprecated in Kilted, removed in Lyrical |

```cpp
rclcpp::executors::MultiThreadedExecutor exec;
exec.add_node(node);
exec.spin();
```

`rclcpp::executors::EventsCBGExecutor` takes the same `add_node` and `spin` calls.
Its second constructor argument is the number of threads: the default `0` uses one per CPU core (at least two), and `1` is the single-threaded replacement for the experimental `EventsExecutor`.
Humble has neither events executor.

One executor spins a node; adding a node to two executors throws.
`spin_some`, `spin_all`, and `spin_once` are executor member functions for integrating with another loop, not for polling in a callback.
The free functions `rclcpp::spin_some(node)` and `rclcpp::spin_all(node, duration)` are deprecated in Lyrical and removed on `rolling`; create an executor and call the member function instead.
`rclcpp::spin(node)` and `rclcpp::spin_until_future_complete(node, future)` remain.

A component container picks its executor on the command line; see `nodes-and-components`.

In rclpy the executors are `rclpy.executors.SingleThreadedExecutor` and `MultiThreadedExecutor`, plus `rclpy.experimental.EventsExecutor` on Jazzy and newer.

## Callback groups

- Default: every callback of a node is in one `MutuallyExclusive` group, so nothing runs in parallel even with `MultiThreadedExecutor`.
- `Reentrant` group: callbacks in it may run concurrently, including the same callback twice; protect shared state.
- Put a service client and the callback that waits on it in different groups, or the wait deadlocks: the executor cannot deliver the response while the mutually exclusive group is busy waiting.

```cpp
cb_group_ = create_callback_group(rclcpp::CallbackGroupType::MutuallyExclusive);
rclcpp::SubscriptionOptions opts;
opts.callback_group = cb_group_;
sub_ = create_subscription<Msg>("topic", 10, callback, opts);
client_ = create_client<Srv>("service", rclcpp::ServicesQoS(), other_group_);
```

Prefer the asynchronous pattern: `client_->async_send_request(req, [this](Future f) {...})` and return from the callback.
`spin_until_future_complete` belongs in `main` or in tests, never inside a callback.

## QoS

`rclcpp::QoS(10)` means keep last 10, reliable, volatile.
Profiles: `SensorDataQoS()` (best effort, small history) for sensors, `ServicesQoS()` for services, `SystemDefaultsQoS()` to defer to the middleware, `QoS(1).transient_local()` for latched state such as a map or a static transform.
`BestAvailableQoS()` (Jazzy and newer) adapts to the endpoints that already exist, which suits tools and bridges.

Compatibility, publisher versus subscription:

| Publisher | Subscription | Result |
| --- | --- | --- |
| reliable | reliable | ok |
| reliable | best effort | ok |
| best effort | reliable | incompatible, no data |
| volatile | transient local | incompatible, no data |
| transient local | volatile | ok, late joiners get nothing |

Other policies: `deadline`, `lifespan`, `liveliness`, and the `history` depth.
A mismatch is reported once by rclcpp as a QoS incompatibility warning; `ros2 topic info -v /topic` shows both sides.
These rules are the DDS ones: `rmw_zenoh_cpp` has essentially no incompatible combinations, so test on the RMW the system ships with.

Diagnosing "no messages":

1. `ros2 topic info -v /topic` for the QoS of each endpoint and the node names.
2. `ros2 topic hz /topic` and `ros2 topic echo --qos-reliability best_effort /topic` to match the publisher.
3. Same `ROS_DOMAIN_ID` and `RMW_IMPLEMENTATION` on both sides, and with `rmw_zenoh_cpp` a running router (`ros2 run rmw_zenoh_cpp rmw_zenohd`); `ros2 doctor --report`.
4. The subscription handle is kept alive and the node is being spun.
