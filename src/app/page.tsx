"use client";

import React, { useState, useEffect, useRef } from 'react';
import { Upload, Send, User, Lock, FileText, Bot, Loader2, LogOut, MessageSquare, Plus, Trash2 } from 'lucide-react';

const getApiUrl = () => {
  if (typeof window !== 'undefined') {
    return `${window.location.protocol}//${window.location.hostname}:8080`;
  }
  return process.env.NEXT_PUBLIC_API_URL || 'http://localhost:8080';
};

type Message = {
  role: 'user' | 'assistant';
  content: string;
};

export default function EnterpriseRAG() {
  const [isLoggedIn, setIsLoggedIn] = useState(false);
  const [token, setToken] = useState('');
  const [user, setUser] = useState<{ username: string, role: string, department: string } | null>(null);
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [messages, setMessages] = useState<Message[]>([]);
  const [documents, setDocuments] = useState<string[]>([]);
  const [uploadStatus, setUploadStatus] = useState<{ type: 'success' | 'error', msg: string } | null>(null);
  const [isUploading, setIsUploading] = useState(false);

  const [input, setInput] = useState('');
  const [isLoading, setIsLoading] = useState(false);

  const [sessions, setSessions] = useState<{ id: string, title: string, updated_at: string }[]>([]);
  const [currentSessionId, setCurrentSessionId] = useState<string | null>(null);

  const messagesEndRef = useRef<HTMLDivElement>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    messagesEndRef.current?.scrollIntoView({ behavior: 'smooth' });
  }, [messages]);

  const handleLogin = async (e: React.FormEvent) => {
    e.preventDefault();
    setIsLoading(true);
    try {
      const formData = new FormData();
      formData.append('username', username);
      formData.append('password', password);

      const res = await fetch(`${getApiUrl()}/api/v1/auth/login`, {
        method: 'POST',
        body: formData,
      });

      if (!res.ok) throw new Error('Login failed');
      const data = await res.json();
      setToken(data.access_token);

      // Get user info
      const userRes = await fetch(`${getApiUrl()}/api/v1/auth/me`, {
        headers: { 'Authorization': `Bearer ${data.access_token}` }
      });
      const userData = await userRes.json();
      setUser(userData);
      setIsLoggedIn(true);
      setCurrentSessionId(null);
      setMessages([{ role: 'assistant', content: `Welcome back, ${userData.username}. I am your Enterprise Knowledge Assistant. How can I help you today?` }]);
      fetchSessions(data.access_token);
      fetchDocuments(data.access_token);
    } catch (err) {
      alert("Invalid credentials. Try admin/admin, hr/hr, or user/user");
    } finally {
      setIsLoading(false);
    }
  };

  const handleLogout = () => {
    setIsLoggedIn(false);
    setToken('');
    setUser(null);
    setMessages([]);
    setSessions([]);
    setCurrentSessionId(null);
    setDocuments([]);
  };

  const fetchDocuments = async (authToken: string = token) => {
    if (!authToken) return;
    try {
      const res = await fetch(`${getApiUrl()}/api/v1/documents/list`, {
        headers: { 'Authorization': `Bearer ${authToken}` }
      });
      if (res.ok) {
        const data = await res.json();
        setDocuments(data.documents || []);
      }
    } catch (err) {
      console.error("Failed to fetch documents", err);
    }
  };

  const handleDeleteDocument = async (filename: string) => {
    if (!window.confirm(`Are you sure you want to delete ${filename}?`)) return;
    try {
      const res = await fetch(`${getApiUrl()}/api/v1/documents/${encodeURIComponent(filename)}`, {
        method: 'DELETE',
        headers: { 'Authorization': `Bearer ${token}` }
      });
      if (res.ok) {
        setUploadStatus({ type: 'success', msg: `Successfully deleted ${filename}` });
        fetchDocuments();
      } else {
        const data = await res.json();
        setUploadStatus({ type: 'error', msg: data.detail || `Failed to delete ${filename}` });
      }
    } catch (err: any) {
      setUploadStatus({ type: 'error', msg: `Error: ${err.message}` });
    }
  };

  const fetchSessions = async (authToken: string = token) => {
    if (!authToken) return;
    try {
      const res = await fetch(`${getApiUrl()}/api/v1/chat/sessions`, {
        headers: { 'Authorization': `Bearer ${authToken}` }
      });
      if (res.ok) {
        setSessions(await res.json());
      }
    } catch (err) {
      console.error("Failed to fetch sessions", err);
    }
  };

  const loadSession = async (sessionId: string) => {
    try {
      setIsLoading(true);
      const res = await fetch(`${getApiUrl()}/api/v1/chat/sessions/${sessionId}`, {
        headers: { 'Authorization': `Bearer ${token}` }
      });
      if (res.ok) {
        const data = await res.json();
        setCurrentSessionId(data.session_id);
        setMessages(data.messages);
      }
    } catch (err) {
      console.error("Failed to load session", err);
    } finally {
      setIsLoading(false);
    }
  };

  const createNewSession = () => {
    setCurrentSessionId(null);
    setMessages([{ role: 'assistant', content: `Welcome back, ${user?.username}. I am your Enterprise Knowledge Assistant. How can I help you today?` }]);
  };

  const handleSendMessage = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!input.trim() || !token) return;

    const userMsg: Message = { role: 'user', content: input };
    const newMessages = [...messages, userMsg];
    setMessages(newMessages);
    setInput('');
    setIsLoading(true);

    const assistantMsgIndex = newMessages.length;
    setMessages([...newMessages, { role: 'assistant', content: '' }]);

    try {
      const res = await fetch(`${getApiUrl()}/api/v1/chat/ask`, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          'Authorization': `Bearer ${token}`
        },
        body: JSON.stringify({ query: input, session_id: currentSessionId }),
      });

      if (!res.ok) throw new Error('Failed to get response');

      const reader = res.body?.getReader();
      if (!reader) throw new Error('No reader available');

      const decoder = new TextDecoder();
      let assistantContent = '';

      while (true) {
        const { done, value } = await reader.read();
        if (done) break;

        const chunk = decoder.decode(value, { stream: true });
        const lines = chunk.split('\n');

        for (const line of lines) {
          if (!line.trim()) continue;
          try {
            const data = JSON.parse(line);
            if (data.type === 'content') {
              assistantContent += data.content;
              setMessages(prev => {
                const updated = [...prev];
                updated[assistantMsgIndex].content = assistantContent;
                return updated;
              });
            } else if (data.type === 'session') {
              if (!currentSessionId) {
                setCurrentSessionId(data.session_id);
                fetchSessions();
              }
            } else if (data.type === 'error') {
              throw new Error(data.content);
            }
          } catch (e) {
            console.error("Error parsing stream line", e);
          }
        }
      }
    } catch (err: any) {
      setMessages(prev => {
        const updated = [...prev];
        updated[assistantMsgIndex].content = `Error: ${err.message || 'An error occurred while fetching the response.'}`;
        return updated;
      });
    } finally {
      setIsLoading(false);
    }
  };

  const pollTaskStatus = async (taskId: string, fileName: string) => {
    try {
      const res = await fetch(`${getApiUrl()}/api/v1/documents/task/${taskId}`, {
        headers: { 'Authorization': `Bearer ${token}` }
      });
      const data = await res.json();

      if (data.status === 'SUCCESS') {
        setUploadStatus({ type: 'success', msg: data.result?.message || `Successfully processed ${fileName}` });
        setIsUploading(false);
        fetchDocuments();
      } else if (data.status === 'FAILURE') {
        setUploadStatus({ type: 'error', msg: `Processing failed: ${data.error}` });
        setIsUploading(false);
      } else {
        const statusMsg = data.details?.status || 'Processing document...';
        setUploadStatus({ type: 'success', msg: statusMsg });
        setTimeout(() => pollTaskStatus(taskId, fileName), 2000);
      }
    } catch (err: any) {
      setUploadStatus({ type: 'error', msg: 'Disconnected from processing status.' });
      setIsUploading(false);
    }
  };

  const handleFileUpload = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (!file || !token) return;

    if (!file.name.endsWith('.pdf')) {
      setUploadStatus({ type: 'error', msg: 'Only PDF files are supported.' });
      return;
    }

    setIsUploading(true);
    setUploadStatus({ type: 'success', msg: 'Uploading document...' });
    const formData = new FormData();
    formData.append('file', file);

    try {
      const res = await fetch(`${getApiUrl()}/api/v1/documents/upload-doc`, {
        method: 'POST',
        headers: {
          'Authorization': `Bearer ${token}`
        },
        body: formData,
      });

      const data = await res.json();
      if (!res.ok) {
        throw new Error(data.detail || 'Upload failed');
      }

      if (data.status === 'processing' && data.task_id) {
        setUploadStatus({ type: 'success', msg: data.message });
        pollTaskStatus(data.task_id, file.name);
      } else {
        setUploadStatus({ type: 'success', msg: data.message || `Successfully uploaded ${file.name}` });
        setIsUploading(false);
        fetchDocuments();
      }

    } catch (err: any) {
      setUploadStatus({ type: 'error', msg: err.message || 'Failed to upload document.' });
      setIsUploading(false);
    } finally {
      if (fileInputRef.current) fileInputRef.current.value = '';
    }
  };

  if (!isLoggedIn) {
    return (
      <div className="min-h-screen bg-neutral-950 text-neutral-200 flex items-center justify-center p-4 selection:bg-indigo-500/30">
        <div className="w-full max-w-md bg-neutral-900 border border-neutral-800 rounded-2xl shadow-2xl overflow-hidden backdrop-blur-sm">
          <div className="p-8 border-b border-neutral-800 bg-neutral-900/50">
            <div className="w-12 h-12 bg-indigo-500/10 rounded-xl flex items-center justify-center mb-6">
              <Lock className="w-6 h-6 text-indigo-400" />
            </div>
            <h1 className="text-2xl font-semibold mb-2 tracking-tight">Enterprise Access</h1>
            <p className="text-sm text-neutral-400">Authenticate to access the secured knowledge base.</p>
          </div>
          <form onSubmit={handleLogin} className="p-8 space-y-5">
            <div className="space-y-4">
              <div>
                <label className="block text-xs font-medium text-neutral-400 uppercase tracking-wider mb-2">Username</label>
                <div className="relative">
                  <User className="absolute left-3 top-1/2 -translate-y-1/2 w-4 h-4 text-neutral-500" />
                  <input
                    type="text"
                    id="username"
                    name="username"
                    value={username}
                    onChange={(e) => setUsername(e.target.value)}
                    className="w-full bg-neutral-950 border border-neutral-800 rounded-xl pl-10 pr-4 py-3 text-sm focus:outline-none focus:ring-2 focus:ring-indigo-500/50 focus:border-indigo-500 transition-all placeholder:text-neutral-600"
                    placeholder="Enter username"
                    required
                  />
                </div>
              </div>
              <div>
                <label className="block text-xs font-medium text-neutral-400 uppercase tracking-wider mb-2">Password</label>
                <div className="relative">
                  <Lock className="absolute left-3 top-1/2 -translate-y-1/2 w-4 h-4 text-neutral-500" />
                  <input
                    type="password"
                    id="password"
                    name="password"
                    value={password}
                    onChange={(e) => setPassword(e.target.value)}
                    className="w-full bg-neutral-950 border border-neutral-800 rounded-xl pl-10 pr-4 py-3 text-sm focus:outline-none focus:ring-2 focus:ring-indigo-500/50 focus:border-indigo-500 transition-all placeholder:text-neutral-600"
                    placeholder="••••••••"
                    required
                  />
                </div>
              </div>
            </div>
            <button
              type="submit"
              disabled={isLoading}
              className="w-full bg-indigo-500 hover:bg-indigo-600 text-white font-medium rounded-xl py-3 text-sm transition-colors flex items-center justify-center disabled:opacity-50 disabled:cursor-not-allowed"
            >
              {isLoading ? <Loader2 className="w-4 h-4 animate-spin" /> : 'Sign In'}
            </button>
            <div className="text-xs text-center text-neutral-500 mt-4">
              Test Accounts: admin/admin, hr/hr, user/user
            </div>
          </form>
        </div>
      </div>
    );
  }

  return (
    <div className="flex h-screen bg-neutral-950 text-neutral-200 overflow-hidden font-sans selection:bg-indigo-500/30">
      {/* Sidebar */}
      <div className="w-80 bg-neutral-900 border-r border-neutral-800 flex flex-col z-10 shrink-0 shadow-xl">
        <div className="p-6 border-b border-neutral-800 bg-neutral-900/50">
          <div className="flex items-center gap-3 mb-6">
            <div className="w-10 h-10 bg-indigo-500/10 rounded-lg flex items-center justify-center shrink-0">
              <Bot className="w-5 h-5 text-indigo-400" />
            </div>
            <div>
              <h2 className="font-semibold text-neutral-100 tracking-tight">LexiScan Enterprise</h2>
              <div className="flex items-center gap-1.5 mt-1">
                <div className="w-1.5 h-1.5 rounded-full bg-emerald-500 shadow-[0_0_8px_rgba(16,185,129,0.5)]"></div>
                <span className="text-xs text-neutral-400 font-medium tracking-wide">SYSTEM ONLINE</span>
              </div>
            </div>
          </div>

          <div className="bg-neutral-950/50 rounded-xl p-4 border border-neutral-800/80">
            <p className="text-xs font-medium text-neutral-500 uppercase tracking-wider mb-3">Active Session</p>
            <div className="space-y-2.5 text-sm">
              <div className="flex justify-between items-center group">
                <span className="text-neutral-500 group-hover:text-neutral-400 transition-colors">User</span>
                <span className="font-medium text-neutral-200">{user?.username}</span>
              </div>
              <div className="flex justify-between items-center group">
                <span className="text-neutral-500 group-hover:text-neutral-400 transition-colors">Role</span>
                <span className="px-2 py-0.5 bg-indigo-500/10 text-indigo-400 rounded-md text-xs font-medium border border-indigo-500/20">{user?.role}</span>
              </div>
              <div className="flex justify-between items-center group">
                <span className="text-neutral-500 group-hover:text-neutral-400 transition-colors">Dept</span>
                <span className="text-neutral-300">{user?.department}</span>
              </div>
            </div>
          </div>
        </div>

        <div className="p-6 flex-1 flex flex-col justify-end min-h-0">
          <div className="flex-1 overflow-y-auto min-h-0 custom-scrollbar pr-2 mb-6">
            <div className="flex items-center justify-between mb-3 text-xs font-medium text-neutral-500 uppercase tracking-wider">
              <span>Chat History</span>
              <button onClick={createNewSession} className="hover:text-indigo-400 p-1 hover:bg-neutral-800 rounded-md transition-colors"><Plus className="w-4 h-4" /></button>
            </div>
            <div className="space-y-1">
              {sessions.map(s => (
                <button
                  key={s.id}
                  onClick={() => loadSession(s.id)}
                  className={`w-full text-left flex items-center gap-3 px-3 py-2.5 rounded-lg text-sm transition-colors ${currentSessionId === s.id ? 'bg-indigo-500/10 text-indigo-400 font-medium' : 'text-neutral-400 hover:bg-neutral-800 hover:text-neutral-200'}`}
                >
                  <MessageSquare className="w-4 h-4 shrink-0" />
                  <span className="truncate">{s.title}</span>
                </button>
              ))}
            </div>
          </div>

          {/* Document Management section */}
          <div className="mb-6">
            <div className="flex items-center justify-between mb-3 text-[10px] font-semibold text-neutral-500 uppercase tracking-widest">
              <span>Documents</span>
              <button
                onClick={() => fileInputRef.current?.click()}
                disabled={isUploading}
                className="hover:text-indigo-400 disabled:opacity-50"
              >
                {isUploading ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Upload className="w-3.5 h-3.5" />}
              </button>
              <input type="file" ref={fileInputRef} onChange={handleFileUpload} className="hidden" accept=".pdf" />
            </div>

            <div className="space-y-1 max-h-[150px] overflow-y-auto custom-scrollbar pr-1">
              {documents.length === 0 && (
                <p className="text-[10px] text-neutral-600 italic">No documents uploaded.</p>
              )}
              {documents.map(doc => (
                <div key={doc} className="flex flex-col group p-2.5 rounded-lg border border-neutral-800/50 bg-neutral-900/30 hover:bg-neutral-800 hover:border-neutral-700 transition-all">
                  <div className="flex items-start justify-between gap-2 overflow-hidden">
                    <div className="flex items-center gap-2 min-w-0">
                      <FileText className="w-3.5 h-3.5 text-neutral-500 shrink-0" />
                      <span className="text-xs text-neutral-300 truncate font-medium" title={doc}>{doc}</span>
                    </div>
                    <button
                      onClick={() => handleDeleteDocument(doc)}
                      className="opacity-0 group-hover:opacity-100 p-1 text-neutral-500 hover:text-red-400 hover:bg-neutral-950 rounded transition-all shrink-0"
                    >
                      <Trash2 className="w-3.5 h-3.5" />
                    </button>
                  </div>
                </div>
              ))}
            </div>
            {uploadStatus && (
              <div className={`mt-3 p-2 rounded text-[10px] ${uploadStatus.type === 'success' ? 'bg-emerald-500/10 text-emerald-400 border border-emerald-500/20' : 'bg-red-500/10 text-red-400 border border-red-500/20'}`}>
                {uploadStatus.msg}
              </div>
            )}
          </div>

          <button
            onClick={handleLogout}
            className="flex items-center gap-3 px-3 py-2.5 rounded-lg text-sm text-neutral-400 hover:bg-red-500/10 hover:text-red-400 transition-all border border-transparent hover:border-red-500/20"
          >
            <LogOut className="w-4 h-4" />
            <span>Sign Out</span>
          </button>
        </div>
      </div>

      {/* Main Chat Area */}
      <div className="flex-1 flex flex-col bg-neutral-950 relative">
        <div className="absolute inset-0 overflow-hidden pointer-events-none">
          <div className="absolute top-[-10%] left-[-10%] w-[40%] h-[40%] bg-indigo-500/5 blur-[120px] rounded-full"></div>
          <div className="absolute bottom-[-10%] right-[-10%] w-[40%] h-[40%] bg-purple-500/5 blur-[120px] rounded-full"></div>
        </div>

        {/* Header */}
        <div className="h-16 border-b border-neutral-800/80 bg-neutral-950/80 backdrop-blur-md flex items-center px-8 z-10 shrink-0">
          <h1 className="text-lg font-medium tracking-tight text-neutral-100">Enterprise Search Query</h1>
        </div>

        {/* Messages */}
        <div className="flex-1 overflow-y-auto p-8 space-y-8 z-10 custom-scrollbar">
          {messages.length === 0 && (
            <div className="h-full flex flex-col items-center justify-center text-center max-w-sm mx-auto opacity-50">
              <Bot className="w-12 h-12 mb-4 text-neutral-600" />
              <p className="text-neutral-400 text-sm">Ask a specific question. Your results will be securely filtered based on your department and role.</p>
            </div>
          )}
          {messages.map((msg, idx) => (
            <div key={idx} className={`flex gap-4 max-w-4xl mx-auto ${msg.role === 'user' ? 'flex-row-reverse' : ''}`}>
              <div className={`w-10 h-10 rounded-xl flex items-center justify-center shrink-0 ${msg.role === 'user'
                ? 'bg-neutral-800 text-neutral-300'
                : 'bg-indigo-500/10 text-indigo-400 border border-indigo-500/20 shadow-[0_0_15px_rgba(99,102,241,0.1)]'
                }`}>
                {msg.role === 'user' ? <User className="w-5 h-5" /> : <Bot className="w-5 h-5" />}
              </div>
              <div className={`p-5 rounded-2xl text-[15px] leading-relaxed max-w-[85%] ${msg.role === 'user'
                ? 'bg-neutral-800/80 text-neutral-200 border border-neutral-700/50'
                : 'bg-neutral-900 border border-neutral-800 shadow-xl text-neutral-300'
                }`}>
                {msg.content}
              </div>
            </div>
          ))}
          {isLoading && (
            <div className="flex gap-4 max-w-4xl mx-auto">
              <div className="w-10 h-10 rounded-xl bg-indigo-500/10 border border-indigo-500/20 text-indigo-400 flex items-center justify-center shrink-0">
                <Bot className="w-5 h-5" />
              </div>
              <div className="p-5 rounded-2xl bg-neutral-900 border border-neutral-800 min-w-[100px] flex items-center justify-center">
                <div className="flex gap-1.5">
                  <div className="w-2 h-2 rounded-full bg-neutral-500 animate-bounce" style={{ animationDelay: '0ms' }}></div>
                  <div className="w-2 h-2 rounded-full bg-neutral-500 animate-bounce" style={{ animationDelay: '150ms' }}></div>
                  <div className="w-2 h-2 rounded-full bg-neutral-500 animate-bounce" style={{ animationDelay: '300ms' }}></div>
                </div>
              </div>
            </div>
          )}
          <div ref={messagesEndRef} />
        </div>

        {/* Input Form */}
        <div className="p-6 bg-gradient-to-t from-neutral-950 via-neutral-950 to-transparent z-10 shrink-0">
          <form onSubmit={handleSendMessage} className="max-w-4xl mx-auto relative group">
            <div className="absolute -inset-1 bg-gradient-to-r from-indigo-500/20 to-purple-500/20 rounded-2xl blur opacity-0 group-hover:opacity-100 transition duration-500"></div>
            <div className="relative flex items-center bg-neutral-900 border border-neutral-800 hover:border-neutral-700 rounded-2xl p-2 shadow-2xl transition-colors focus-within:border-indigo-500/50 focus-within:ring-1 focus-within:ring-indigo-500/50">
              <input
                type="text"
                value={input}
                onChange={(e) => setInput(e.target.value)}
                placeholder="Ask your secure Enterprise Knowledge base..."
                className="flex-1 bg-transparent border-none text-neutral-200 px-4 py-3 focus:outline-none placeholder:text-neutral-600 text-[15px]"
                disabled={isLoading}
              />
              <button
                type="submit"
                disabled={isLoading || !input.trim()}
                className="p-3 bg-indigo-500 hover:bg-indigo-600 text-white rounded-xl disabled:opacity-50 disabled:cursor-not-allowed transition-all shadow-[0_0_15px_rgba(99,102,241,0.3)] hover:shadow-[0_0_20px_rgba(99,102,241,0.5)]"
              >
                <Send className="w-5 h-5" />
              </button>
            </div>
            <div className="text-center mt-3 text-[11px] font-medium tracking-wide text-neutral-600 uppercase">
              Enterprise LexiScan powered by Retrieval-Augmented Generation
            </div>
          </form>
        </div>
      </div>
    </div>
  );
}
