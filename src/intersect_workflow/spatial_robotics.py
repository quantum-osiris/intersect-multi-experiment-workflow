"""3D Spatial Robotics Path Planner & Collision-Avoidance Kinematics (Sprint 8).

Implements 3D spatial trajectory planning and 6-DOF inverse kinematics for the
Automated Chemical Lab (ACL) sample transfer robot:
- Point3D & ObstacleBox3D: 3D Cartesian workspace geometry (mm) and obstacle AABBs.
- TrajectoryWaypoint & RoboticTrajectoryReport: Collision-free 3D waypoints,
  6-DOF joint angles (deg), path length (mm), transit duration (s), and minimum
  obstacle clearance certificate.
- LabSpatialPathPlanner: 3D A* obstacle-avoidance path planner across ACL stations.
"""

from __future__ import annotations

import heapq
import math
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple


@dataclass(frozen=True)
class Point3D:
    """3D Cartesian coordinate in millimeters (mm)."""

    x: float
    y: float
    z: float

    def distance_to(self, other: "Point3D") -> float:
        return math.sqrt(
            (self.x - other.x) ** 2
            + (self.y - other.y) ** 2
            + (self.z - other.z) ** 2
        )

    def to_dict(self) -> Dict[str, float]:
        return {"x": round(self.x, 2), "y": round(self.y, 2), "z": round(self.z, 2)}


@dataclass(frozen=True)
class ObstacleBox3D:
    """Axis-aligned 3D obstacle bounding box in the laboratory workspace (mm)."""

    obstacle_id: str
    min_pt: Point3D
    max_pt: Point3D

    def contains(self, pt: Point3D, clearance_mm: float = 25.0) -> bool:
        return (
            (self.min_pt.x - clearance_mm) <= pt.x <= (self.max_pt.x + clearance_mm)
            and (self.min_pt.y - clearance_mm) <= pt.y <= (self.max_pt.y + clearance_mm)
            and (self.min_pt.z - clearance_mm) <= pt.z <= (self.max_pt.z + clearance_mm)
        )

    def distance_to_point(self, pt: Point3D) -> float:
        dx = max(self.min_pt.x - pt.x, 0.0, pt.x - self.max_pt.x)
        dy = max(self.min_pt.y - pt.y, 0.0, pt.y - self.max_pt.y)
        dz = max(self.min_pt.z - pt.z, 0.0, pt.z - self.max_pt.z)
        return math.sqrt(dx * dx + dy * dy + dz * dz)


@dataclass
class TrajectoryWaypoint:
    """Single 3D waypoint and 6-DOF inverse-kinematics joint configuration."""

    index: int
    position_mm: Point3D
    joint_angles_deg: List[float]
    elapsed_time_s: float

    def to_dict(self) -> Dict[str, Any]:
        return {
            "index": self.index,
            "position_mm": self.position_mm.to_dict(),
            "joint_angles_deg": [round(a, 2) for a in self.joint_angles_deg],
            "elapsed_time_s": round(self.elapsed_time_s, 3),
        }


@dataclass
class RoboticTrajectoryReport:
    """Collision-free 3D trajectory report between two ACL laboratory stations."""

    from_station: str
    to_station: str
    collision_free: bool
    total_distance_mm: float
    estimated_transit_time_s: float
    min_obstacle_clearance_mm: float
    waypoints: List[TrajectoryWaypoint] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "from_station": self.from_station,
            "to_station": self.to_station,
            "collision_free": self.collision_free,
            "total_distance_mm": round(self.total_distance_mm, 2),
            "estimated_transit_time_s": round(self.estimated_transit_time_s, 3),
            "min_obstacle_clearance_mm": round(self.min_obstacle_clearance_mm, 2),
            "waypoint_count": len(self.waypoints),
            "waypoints": [w.to_dict() for w in self.waypoints],
        }


class LabSpatialPathPlanner:
    """3D A* collision-free trajectory and 6-DOF inverse-kinematics planner for ACL robots."""

    def __init__(
        self,
        grid_step_mm: float = 100.0,
        clearance_mm: float = 30.0,
        cruise_speed_mm_s: float = 250.0,
    ) -> None:
        self.grid_step_mm = grid_step_mm
        self.clearance_mm = clearance_mm
        self.cruise_speed_mm_s = cruise_speed_mm_s

        self.stations: Dict[str, Point3D] = {
            "synthesis_reactor": Point3D(0.0, 0.0, 200.0),
            "acl_sample_robot": Point3D(200.0, 100.0, 200.0),
            "gc_instrument": Point3D(600.0, 0.0, 200.0),
            "hplc_instrument": Point3D(600.0, 300.0, 200.0),
            "xrm_instrument": Point3D(600.0, -300.0, 300.0),
            "archive_vault": Point3D(900.0, 100.0, 100.0),
        }
        self.obstacles: List[ObstacleBox3D] = [
            ObstacleBox3D(
                obstacle_id="fume_hood_divider_column",
                min_pt=Point3D(280.0, -60.0, 0.0),
                max_pt=Point3D(340.0, 60.0, 380.0),
            ),
            ObstacleBox3D(
                obstacle_id="xrm_radiation_shield_baffle",
                min_pt=Point3D(440.0, -250.0, 0.0),
                max_pt=Point3D(520.0, -150.0, 350.0),
            ),
        ]

    @staticmethod
    def solve_6dof_inverse_kinematics(target: Point3D) -> List[float]:
        """Analytical 6-DOF anthropomorphic arm inverse kinematics (theta_1..theta_6 in degrees)."""
        l1 = 450.0  # upper arm link length (mm)
        l2 = 450.0  # forearm link length (mm)
        theta1 = math.degrees(math.atan2(target.y, max(1e-3, target.x)))
        r_horiz = math.sqrt(target.x**2 + target.y**2)
        d = min(l1 + l2 - 1.0, math.sqrt(r_horiz**2 + target.z**2))
        cos_elbow = max(-1.0, min(1.0, (d**2 - l1**2 - l2**2) / (2.0 * l1 * l2)))
        theta3 = math.degrees(math.acos(cos_elbow))
        alpha = math.atan2(target.z, max(1e-3, r_horiz))
        beta = math.acos(max(-1.0, min(1.0, (l1**2 + d**2 - l2**2) / (2.0 * l1 * max(1.0, d)))))
        theta2 = math.degrees(alpha + beta)
        # Keep gripper level (vertical orientation lock)
        theta4 = 0.0
        theta5 = -(theta2 - theta3)
        theta6 = -theta1
        return [theta1, theta2, theta3, theta4, theta5, theta6]

    def _is_collision_free(self, pt: Point3D) -> bool:
        if pt.z < 50.0 or pt.z > 600.0:
            return False
        return not any(obs.contains(pt, self.clearance_mm) for obs in self.obstacles)

    def _segment_collision_free(self, a: Point3D, b: Point3D, samples: int = 8) -> bool:
        for i in range(1, samples):
            t = i / samples
            interp = Point3D(
                a.x + t * (b.x - a.x),
                a.y + t * (b.y - a.y),
                a.z + t * (b.z - a.z),
            )
            if not self._is_collision_free(interp):
                return False
        return True

    def plan_trajectory(
        self,
        from_station: str,
        to_station: str,
    ) -> RoboticTrajectoryReport:
        """Compute a collision-free 3D A* trajectory between from_station and to_station."""
        if from_station not in self.stations:
            raise KeyError(f"Unknown start station '{from_station}'")
        if to_station not in self.stations:
            raise KeyError(f"Unknown destination station '{to_station}'")

        start = self.stations[from_station]
        goal = self.stations[to_station]
        step = self.grid_step_mm

        open_heap: List[Tuple[float, float, Tuple[float, float, float]]] = []
        start_key = (round(start.x, 1), round(start.y, 1), round(start.z, 1))
        goal_key = (round(goal.x, 1), round(goal.y, 1), round(goal.z, 1))
        heapq.heappush(open_heap, (start.distance_to(goal), 0.0, start_key))

        came_from: Dict[Tuple[float, float, float], Tuple[float, float, float]] = {}
        g_score: Dict[Tuple[float, float, float], float] = {start_key: 0.0}
        visited: set[Tuple[float, float, float]] = set()

        directions = [
            (dx * step, dy * step, dz * step)
            for dx in (-1, 0, 1)
            for dy in (-1, 0, 1)
            for dz in (-1, 0, 1)
            if not (dx == 0 and dy == 0 and dz == 0)
        ]

        found_goal = False
        max_expansions = 1500
        expansions = 0

        while open_heap and expansions < max_expansions:
            _, curr_g, curr_k = heapq.heappop(open_heap)
            if curr_k in visited:
                continue
            visited.add(curr_k)
            expansions += 1

            curr_pt = Point3D(*curr_k)
            if curr_pt.distance_to(goal) <= step * 1.1 and self._segment_collision_free(
                curr_pt, goal
            ):
                if curr_k != goal_key:
                    came_from[goal_key] = curr_k
                found_goal = True
                break

            for dx, dy, dz in directions:
                nxt_pt = Point3D(curr_pt.x + dx, curr_pt.y + dy, curr_pt.z + dz)
                if not self._is_collision_free(nxt_pt):
                    continue
                if not self._segment_collision_free(curr_pt, nxt_pt, samples=4):
                    continue
                nxt_k = (round(nxt_pt.x, 1), round(nxt_pt.y, 1), round(nxt_pt.z, 1))
                tentative_g = curr_g + curr_pt.distance_to(nxt_pt)
                if tentative_g < g_score.get(nxt_k, float("inf")):
                    came_from[nxt_k] = curr_k
                    g_score[nxt_k] = tentative_g
                    f_val = tentative_g + nxt_pt.distance_to(goal)
                    heapq.heappush(open_heap, (f_val, tentative_g, nxt_k))

        path_keys: List[Tuple[float, float, float]] = []
        if found_goal:
            curr = goal_key
            while curr in came_from:
                path_keys.append(curr)
                curr = came_from[curr]
            path_keys.append(start_key)
            path_keys.reverse()
        else:
            # High-clearance overhead bridge fallback at Z=450mm above all obstacles
            path_keys = [
                start_key,
                (start.x, start.y, 450.0),
                (goal.x, goal.y, 450.0),
                goal_key,
            ]

        waypoints: List[TrajectoryWaypoint] = []
        total_dist = 0.0
        elapsed_s = 0.0
        min_clearance = float("inf")

        for idx, k in enumerate(path_keys):
            pt = Point3D(*k)
            if idx > 0:
                prev_pt = Point3D(*path_keys[idx - 1])
                seg_d = prev_pt.distance_to(pt)
                total_dist += seg_d
                # Trapezoidal acceleration/cruise time estimate
                elapsed_s += seg_d / max(1.0, self.cruise_speed_mm_s) + 0.08
            for obs in self.obstacles:
                min_clearance = min(min_clearance, obs.distance_to_point(pt))

            waypoints.append(
                TrajectoryWaypoint(
                    index=idx,
                    position_mm=pt,
                    joint_angles_deg=self.solve_6dof_inverse_kinematics(pt),
                    elapsed_time_s=elapsed_s,
                )
            )

        return RoboticTrajectoryReport(
            from_station=from_station,
            to_station=to_station,
            collision_free=(min_clearance >= self.clearance_mm),
            total_distance_mm=total_dist,
            estimated_transit_time_s=elapsed_s,
            min_obstacle_clearance_mm=(min_clearance if min_clearance < float("inf") else 500.0),
            waypoints=waypoints,
        )
