import {useEffect, useState} from 'react';
import {readLastList, readMatchJson, saveLastList} from './match-data.js';
import {MATCH_LIST_REFRESH_MS} from './match-refresh-notice.js';
import {startForegroundPoll} from './foreground-poll.js';

// 첫 목록을 받지 못했을 때 다음 정기 갱신(1분)까지 기다리지 않는다.
const RETRY_MS = 5000;
const KEPT = '/api/matches?scope=recent';
const empty = {path:null,data:null,checked:false,error:false};

export function useMatchData(path, everyMs=MATCH_LIST_REFRESH_MS, read=readMatchJson) {
  const [state,setState]=useState(empty);
  const [attempt,setAttempt]=useState(0);
  useEffect(()=>{
    if (!path) {
      setState(empty);
      return;
    }
    let stopped=false, active=null, loaded=false, retryTimer=null;
    if (path===KEPT) readLastList(path).then(saved=>{
      if (saved && !stopped && !loaded) setState(old=>old.path===path && old.data?old:{path,read,data:saved.data,checked:false,error:old.path===path && old.error,savedAt:saved.savedAt});
    });
    const load=async()=>{
      if (stopped || active) return;
      const controller=new AbortController(); active=controller;
      const timer=setTimeout(()=>controller.abort(),15000);
      try {
        const data=await read(path,controller.signal);
        loaded=true;
        if (!stopped) setState({path,read,data,checked:true,error:false});
        if (path===KEPT) saveLastList(path,data);
      } catch (error) {
        if (!stopped) setState(old=>({path,read,data:(old.path===path && old.read===read) || (path.startsWith('/api/matches?') && old.path?.startsWith('/api/matches?'))?old.data:null,checked:true,error:true,errorStatus:error.status ?? null,savedAt:old.path===path?old.savedAt:undefined}));
        if (!stopped && !loaded && path===KEPT) {clearTimeout(retryTimer); retryTimer=setTimeout(load,RETRY_MS);}
      } finally {clearTimeout(timer); active=null;}
    };
    const stopPolling=startForegroundPoll(load,everyMs);
    return ()=>{stopped=true;clearTimeout(retryTimer);stopPolling();active?.abort();};
  },[path,everyMs,attempt,read]);
  const previousList = path?.startsWith('/api/matches?') && state.path?.startsWith('/api/matches?');
  return {...(state.path===path && state.read===read?state:{data:previousList?state.data:null,checked:false,error:false}),retry:()=>setAttempt(n=>n+1)};
}
