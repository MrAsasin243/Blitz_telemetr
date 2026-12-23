"""Minimal example: connect, reset and run one random-action episode."""
from __future__ import annotations
import random
from tank_env import TankArenaEnv


def main() -> None:
    rng = random.Random(7)
    with TankArenaEnv(entity_id="A1", frames_per_step=2) as env:
        observation, info = env.reset(seed=7)
        print("episode:", info.get("match_id"), "tank:", observation["self"]["entity_id"])
        total_reward = 0.0
        for step in range(3000):
            action = {
                "throttle": rng.choice([-0.25, 0.0, 0.5, 1.0]),
                "turn": rng.uniform(-0.7, 0.7),
                "turret": rng.uniform(-1.0, 1.0),
                "fire": rng.random() < 0.12,
            }
            observation, reward, terminated, truncated, info = env.step(action)
            total_reward += reward
            if step % 100 == 0:
                own = observation["self"]
                print(f"step={step:4d} time={observation['time']:6.1f}s hp={own['hp']:4d} reward={total_reward:7.2f}")
            if terminated or truncated:
                print("episode finished:", info, "total_reward:", round(total_reward, 3))
                break
        telemetry_path = env.save_telemetry(f"runs/random-agent-{7}.jsonl")
        print("telemetry saved:", telemetry_path)


if __name__ == "__main__":
    main()
