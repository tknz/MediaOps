"""Plex section identity, classification and storage policy."""
import re
from pathlib import PurePosixPath

from . import library_audit as audit

FIELDS = {
    'category': ('Movie', 'TV', 'Music', 'Video', 'Photo', 'Other'),
    'storage': ('local', 'streamed', 'dvr'),
    'audience': ('General', 'Kids'),
    'manager': ('Unmanaged', 'Radarr', 'Sonarr', 'Radarr Kids', 'Sonarr Kids', 'Radarr Stream', 'Sonarr Stream'),
}


def storage_hint(value):
    parts = set(re.findall(r'[a-z]+', str(value).lower()))
    if parts & {'stream', 'streamed', 'streaming', 'remote'}:
        return 'streamed'
    if parts & {'dvr', 'recordings', 'tvrecordings'}:
        return 'dvr'
    return 'local'


def describe(library, overrides=None):
    title = library.get('title') or ''
    key = str(library.get('key') or '')
    uuid = library.get('uuid') or ''
    roots = library.get('paths') or ([library['path']] if library.get('path') else [])
    category = {'movie':'Movie', 'show':'TV', 'artist':'Music', 'photo':'Photo'}.get(library.get('type'), 'Other')
    if category == 'Movie' and str(library.get('agent') or '').endswith('.none'):
        category = 'Video'
    storage = storage_hint(' '.join([title, *roots]))
    audience = 'Kids' if 'kids' in title.lower() else 'General'
    manager = 'Unmanaged'
    if storage != 'dvr' and category in ('Movie', 'TV'):
        manager = 'Radarr' if category == 'Movie' else 'Sonarr'
        manager += ' Stream' if storage == 'streamed' else ' Kids' if audience == 'Kids' else ''
    identity = uuid or 'section-' + key
    row = dict(key=key, uuid=uuid, title=title, roots=roots, identity=identity,
               category=category, storage=storage, audience=audience, manager=manager)
    custom = (overrides or {}).get(identity, {})
    row.update({k:v for k,v in custom.items() if v in FIELDS.get(k, ())})
    row['custom'] = list(custom)
    return row


def overrides(db):
    return audit.state(db, 'section-overrides') or {}


def sections(db):
    raw = audit.state(db, 'plex-sections') or {}
    custom = overrides(db)
    return [describe(s, custom) for s in raw.get('items', [])]


def remember(db, libraries):
    payload = {'items': [{k:s.get(k) for k in ('key','uuid','title','type','agent','path','paths')} for s in libraries]}
    if payload != audit.state(db, 'plex-sections'):
        audit.save(db, 'plex-sections', payload)


def storage_for(path, rows=(), section=None):
    # Match directories, never words in media filenames.
    path = str(path or '')
    def root_class(r, root):
        if 'storage' in r['custom'] or len(r['roots']) == 1:
            return r['storage']
        return storage_hint(r['title'] + ' ' + root)

    matches = [(len(root.rstrip('/')), root_class(r, root)) for r in rows for root in r['roots']
               if root and path.startswith(root.rstrip('/') + '/')]
    if matches:
        longest = max(length for length, _ in matches)
        return max((s for length,s in matches if length == longest), key=('local','dvr','streamed').index)
    hint = storage_hint('/'.join(PurePosixPath(path).parent.parts[:3])) if path else 'local'
    if hint != 'local':
        return hint
    return section['storage'] if section else 'unknown'


def playback(db, data):
    rows = sections(db)
    key = str(data.get('library_key') or data.get('section_id') or '')
    title = data.get('library') or data.get('library_name')
    candidates = [r for r in rows if (r['key'] == key if key else r['title'] == title)]
    section = candidates[0] if len(candidates) == 1 else {}
    return dict(library=section.get('title') or title, library_key=key or section.get('key'),
                library_uuid=section.get('uuid') or None,
                storage=storage_for(data.get('file'), rows, section) if section or data.get('file') else None)


def protected(path, rows):
    return storage_for(path, rows) == 'streamed'


def local_files(db, files):
    rows = sections(db)
    return [f for f in files if f.get('storage') != 'streamed' and not protected(f.get('path'), rows)]


def remember_item(index, node, section, storage):
    """A Plex item ID can occur in multiple pages or point to multiple versions."""
    key, kind = node.get('ratingKey'), node.get('type')
    if not key or not kind:
        return
    identity = (str(key), kind)
    value = (section['key'], section['uuid'], section['title'], storage)
    if index.setdefault(identity, value) != value:
        index[identity] = None


def fill_history(db, index):
    """Fill missing attribution only for unambiguous Plex IDs and compatible media types."""
    from sqlalchemy import select
    from ..models import PlexSession as Play

    if not index:
        return 0
    query = select(Play.id, Play.rating_key, Play.media_type, Play.grandparent_rating_key,
                   Play.library_key, Play.library_uuid).where(
        Play.library.is_(None), Play.source.in_(['plex-live', 'tautulli']))
    updates = []
    for row in db.execute(query):
        item = (row.rating_key, row.media_type)
        match = index.get(item)
        if item not in index and row.media_type == 'episode':
            match = index.get((row.grandparent_rating_key, 'show'))
        if not match:
            continue
        key, uuid, title, storage = match
        if (row.library_key and row.library_key != key) or (row.library_uuid and row.library_uuid != uuid):
            continue
        updates.append(dict(id=row.id, library_key=key, library_uuid=uuid or None,
                            library=title, storage=storage))
    if updates:
        db.bulk_update_mappings(Play, updates)
        db.commit()
    return len(updates)
