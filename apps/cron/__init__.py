"""Standalone cron worker — talks to Neo4j directly, runs out-of-process.

Designed to run as a Cloud Run Job (or any one-shot container) so the API
container can scale to zero. The worker:

  1. Opens a Neo4j connection.
  2. Claims due AgentActions whose channels include whatsapp/email.
  3. Sends each via the configured channel sender (Meta WhatsApp / SMTP).
  4. Records the per-channel delivery result in payload.delivered_via.
  5. Marks the action delivered when all configured channels are done.

The in-process notification_poller in the API still handles the 'push' channel
(Socket.IO) when the API is up — both can run safely thanks to per-channel
idempotency in the payload.
"""
