import { useEffect, useRef, useState } from 'react'
import { API_BASE } from '../services/api'

function toWsUrl(base) {
  if (base.startsWith('https://')) {
    return base.replace(/^https:\/\//, 'wss://') + '/ws/live'
  }
  if (base.startsWith('http://')) {
    return base.replace(/^http:\/\//, 'ws://') + '/ws/live'
  }
  const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
  return `${proto}//${window.location.host}${base.replace(/\/$/, '')}/ws/live`
}

export function useSentraSocket() {
  const [connected, setConnected] = useState(false)
  const [lastMessage, setLastMessage] = useState(null)
  const wsRef = useRef(null)

  useEffect(() => {
    let active = true
    let retryTimer = null

    function connect() {
      if (!active) return
      try {
        const ws = new WebSocket(toWsUrl(API_BASE))
        wsRef.current = ws

        ws.onopen = () => {
          if (!active) return
          setConnected(true)
          ws.send('ping')
        }

        ws.onmessage = (event) => {
          if (!active) return
          try {
            const parsed = JSON.parse(event.data)
            setLastMessage(parsed)
          } catch {
            // Ignore non-JSON frames
          }
        }

        ws.onclose = () => {
          if (!active) return
          setConnected(false)
          retryTimer = setTimeout(connect, 5000)
        }

        ws.onerror = () => {
          ws.close()
        }
      } catch {
        setConnected(false)
      }
    }

    connect()
    return () => {
      active = false
      if (retryTimer) clearTimeout(retryTimer)
      wsRef.current?.close()
    }
  }, [])

  return { connected, lastMessage }
}
