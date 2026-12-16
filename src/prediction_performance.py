"""Public performance index: one canonical saved prediction per event."""
def performance_index(records):
    fields = ('prediction_snapshot_id','selection_id','market','label','selection','odds','probability','captured_at','result','settled_at','kickoff')
    return {'scope':'all_ledger_predictions','records':{
        event:{**{key:record.get(key) for key in fields},
               **({'recommendation_status': record['recommendation_status']} if 'recommendation_status' in record else {}),
               'fixture':{key:(record.get('fixture') or {}).get(key)
                          for key in ('sport','league','home','away','year','date')}}
        for event,record in records.items()
    }}
