"""Admin UI for fsxNet IBOL/IBLC (real wire-format InterBBS Oneliners +
Last Callers -- see anetbbs/echomail/fsxnet_sync.py).

Routes:
    GET   /admin/fsxnet/                — list oneliners + last callers (paginated), settings form
    POST  /admin/fsxnet/settings        — enable/disable + network/area config
    POST  /admin/fsxnet/oneliner/<id>/delete
    POST  /admin/fsxnet/lastcaller/<id>/delete
"""
from __future__ import annotations


from flask import (Blueprint, current_app, flash, redirect,
                   render_template, request, url_for)
from flask_login import login_required

from ..features.i18n import translate
from ..models import db, EchomailNetwork, FsxnetOneliner, FsxnetLastCaller
from .access_control import require_admin_or_403 as _admin_required

fsxnet_admin_bp = Blueprint('fsxnet_admin', __name__, url_prefix='/admin/fsxnet')

PER_PAGE = 30


def _env_path():
    from .env_file import env_path
    return env_path()


@fsxnet_admin_bp.route('/')
@login_required
def index():
    _admin_required()
    oneliner_page = request.args.get('oneliner_page', 1, type=int)
    lastcaller_page = request.args.get('lastcaller_page', 1, type=int)
    oneliners = FsxnetOneliner.query.order_by(FsxnetOneliner.created_at.desc()).paginate(
        page=oneliner_page, per_page=PER_PAGE, error_out=False)
    lastcallers = FsxnetLastCaller.query.order_by(FsxnetLastCaller.created_at.desc()).paginate(
        page=lastcaller_page, per_page=PER_PAGE, error_out=False)
    return render_template(
        'admin/fsxnet.html',
        oneliners=oneliners,
        lastcallers=lastcallers,
        ibol_enabled=current_app.config.get('FSXNET_IBOL_ENABLED', False),
        iblc_enabled=current_app.config.get('FSXNET_IBLC_ENABLED', False),
        network_id=current_app.config.get('FSXNET_NETWORK_ID'),
        area_tag=current_app.config.get('FSXNET_AREA_TAG', 'FSX_DAT'),
        system_name=current_app.config.get('FSXNET_SYSTEM_NAME', ''),
        telnet_port=current_app.config.get('FSXNET_TELNET_PORT', ''),
        hide_sysop=current_app.config.get('FSXNET_HIDE_SYSOP', False),
        # BinkP only -- same reasoning as Wall/Last Callers InterBBS:
        # QWK areas are identified by numeric conference number end to
        # end, so a symbolic tag like FSX_DAT could never actually
        # receive real QWK traffic no matter how the EchoArea is made.
        networks=EchomailNetwork.query.filter_by(
            is_active=True, network_type='binkp'
        ).order_by(EchomailNetwork.name).all())


@fsxnet_admin_bp.route('/settings', methods=['POST'])
@login_required
def settings():
    _admin_required()
    from ..core import games_ops
    ibol_enabled = request.form.get('ibol_enabled') == 'on'
    iblc_enabled = request.form.get('iblc_enabled') == 'on'
    try:
        warning = games_ops.save_fsxnet_settings(
            current_app, ibol_enabled, iblc_enabled, request.form.get('network_id'),
            request.form.get('area_tag'), request.form.get('system_name'),
            request.form.get('telnet_port'), request.form.get('hide_sysop') == 'on',
            env_path=_env_path())
    except games_ops.GamesOpError as e:
        detail = str(e)
        if detail == 'Pick a network before enabling fsxNet IBOL/IBLC sharing.':
            detail = translate('gks.admin.aux.fsxnet.network_required', detail)
        elif detail.startswith('fsxNet IBOL/IBLC only works over a BinkP network'):
            detail = translate('gks.stock.fsxnet.binkp_only', detail)
        elif detail == 'Telnet port must be a number between 1 and 65535.':
            detail = translate('gks.admin.aux.fsxnet.bad_port', detail)
        flash(detail, 'danger')
        return redirect(url_for('.index'))
    except Exception as e:
        flash(translate('gks.admin.aux.fsxnet.env_failed',
                        'Settings updated in memory but could not save to .env: {error}', error=e), 'warning')
        return redirect(url_for('.index'))
    if warning:
        flash(warning, 'warning')
        return redirect(url_for('.index'))

    on = translate('gks.admin.aux.copy.on_b8d31e8', 'on')
    off = translate('gks.admin.aux.copy.off_b4dc66d', 'off')
    flash(translate('gks.admin.aux.fsxnet.saved', 'fsxNet settings saved (IBOL: {ibol}, IBLC: {iblc}).',
                    ibol=on if ibol_enabled else off, iblc=on if iblc_enabled else off), 'success')
    return redirect(url_for('.index'))




@fsxnet_admin_bp.route('/oneliner/<int:oneliner_id>/delete', methods=['POST'])
@login_required
def delete_oneliner(oneliner_id):
    _admin_required()
    row = FsxnetOneliner.query.get_or_404(oneliner_id)
    db.session.delete(row)
    db.session.commit()
    flash(translate('gks.admin.aux.fsxnet.oneliner_deleted',
                    'Oneliner #{id} deleted.', id=oneliner_id), 'success')
    return redirect(url_for('.index'))


@fsxnet_admin_bp.route('/lastcaller/<int:lastcaller_id>/delete', methods=['POST'])
@login_required
def delete_lastcaller(lastcaller_id):
    _admin_required()
    row = FsxnetLastCaller.query.get_or_404(lastcaller_id)
    db.session.delete(row)
    db.session.commit()
    flash(translate('gks.admin.aux.fsxnet.lastcaller_deleted',
                    'Last-caller entry #{id} deleted.', id=lastcaller_id), 'success')
    return redirect(url_for('.index'))
