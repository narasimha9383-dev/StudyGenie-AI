"""Study planner routes (/api/planner)."""

from __future__ import annotations

from flask import Blueprint, g, jsonify, request

from core.auth import require_auth
from core.db import serialize_doc
from services import planner_service

planner_bp = Blueprint("planner", __name__, url_prefix="/api/planner")


@planner_bp.get("/")
@planner_bp.get("")
@require_auth
def list_tasks():
    tasks = planner_service.list_tasks(g.user_oid, request.args)
    return jsonify({"success": True, "tasks": serialize_doc(tasks)}), 200


@planner_bp.post("/tasks")
@require_auth
def create_task():
    body = request.get_json(silent=True) or {}
    task = planner_service.create_task(g.user_oid, body)
    return jsonify({"success": True, "task": serialize_doc(task)}), 201


@planner_bp.put("/tasks/<task_id>")
@require_auth
def update_task(task_id: str):
    body = request.get_json(silent=True) or {}
    task = planner_service.update_task(task_id, g.user_oid, body)
    return jsonify({"success": True, "task": serialize_doc(task)}), 200


@planner_bp.delete("/tasks/<task_id>")
@require_auth
def delete_task(task_id: str):
    return jsonify({"success": True, **planner_service.delete_task(task_id, g.user_oid)}), 200


@planner_bp.get("/context")
@require_auth
def context():
    return jsonify({"success": True, **serialize_doc(planner_service.get_study_context(g.user_oid))}), 200


@planner_bp.post("/generate")
@require_auth
def generate():
    body = request.get_json(silent=True) or {}
    result = planner_service.generate_plan(g.user_oid, body)
    return jsonify({"success": True, **serialize_doc(result)}), 200


@planner_bp.get("/analytics")
@require_auth
def analytics():
    return jsonify({"success": True, "analytics": planner_service.get_analytics(g.user_oid)}), 200
