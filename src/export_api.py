"""Endpoints de exportação assíncrona (jobs em segundo plano com progresso)."""
from flask import Blueprint, current_app, jsonify, request

try:
    from .export_service import ExportError
except ImportError:
    from src.export_service import ExportError

bp = Blueprint('export_api', __name__)

_PUBLIC_FIELDS = (
    'status', 'phase', 'message', 'processed', 'total', 'created_at', 'started_at', 'finished_at',
    'filename', 'download_url', 'total_registros', 'execution_time', 'warning', 'error',
)


def _manager():
    return current_app.extensions['export_jobs']


def _public(job):
    data = {key: job[key] for key in _PUBLIC_FIELDS if key in job}
    data['job_id'] = job['id']
    return data


@bp.route('/export-async', methods=['POST'])
def create_export():
    """Inicia uma exportação em segundo plano e retorna o job_id imediatamente."""
    payload = request.get_json(silent=True) or {}
    if not isinstance(payload, dict):
        return jsonify({'error': 'invalid_payload', 'message': 'O corpo da requisição deve ser um objeto JSON.'}), 400
    filtros = payload['filtros'] if isinstance(payload.get('filtros'), dict) else payload
    try:
        job = _manager().submit(filtros)
    except ExportError as exc:
        return jsonify({'error': exc.code, 'message': exc.message}), exc.status
    return jsonify({'job_id': job['id'], 'status': job['status'], 'status_url': f"/export-status/{job['id']}"}), 202


@bp.route('/export-status/<job_id>', methods=['GET'])
def export_status(job_id):
    """Retorna status/progresso do job (queued, running, done ou error)."""
    job = _manager().get(job_id)
    if job is None:
        return jsonify({'error': 'not_found', 'message': 'Job não encontrado (o servidor pode ter sido reiniciado).'}), 404
    return jsonify(_public(job))
